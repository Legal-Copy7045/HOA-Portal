"""Volunteering pages (D-VOLUNTEER, optional feature "volunteering").

Owners, household members and tenants: Volunteer (activities, take a turn,
back out, swap, mark done). The committee running an activity and the
board: Volunteering (set up, gaps, assign, work done log). Every read and
change goes through ``operations.volunteering``, which checks who may see
and do what (out of scope is 404). Every page shows the volunteer notice.
Shifts on a set date and help when needed: ``operations.volunteer_kinds_views``.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core import policy
from core.scoping import system_access
from operations import volunteer_calls, volunteer_kinds_views, volunteer_shifts
from operations import volunteering as svc
from operations.volunteering_models import ActivityKind, ActivityState, GrassHeight, SwapState

TONES = {
    "done": ("success", "Done"),
    "missed": ("danger", "Missed"),
    "late": ("danger", "Not marked done"),
    "open": ("danger", "Nobody yet"),
    "offered": ("warning", "Offered for a swap"),
    "this_week": ("info", "This turn"),
    "taken": ("neutral", "Taken"),
}


def _chips(rows):
    for r in rows:
        r["tone"], r["label"] = TONES[r["state"]]
        if r["state"] == "this_week" and r["turn"].activity.turn_days == 7:
            r["label"] = "This week"
    return rows


# --- Forms -------------------------------------------------------------------------------------

# The shared fields, worded for a kind that has no turns (D-VOLUNTEER-KINDS).
KIND_WORDS = {
    ActivityKind.SHIFTS: {
        "title": (None, "For example: Spring clean-up day."),
        "fair_share_max": ("Most shifts each (optional)", None),
        "fair_share_until": (None, "After this day anyone may take any open shift."),
        "back_out_hours": ("Leave a shift until (hours before it)", None),
        "open_alert_days": ("Ask the backup list when a shift is short (days before)", None),
        "late_days": ("Remind the committee to record a shift (days after)", None),
        "places": ("Where (optional)", "Separated by commas. Shown in the reminder and calendar."),
        "photo_required": ("A photo is needed to record what was done", None),
    },
    ActivityKind.ON_CALL: {
        "title": (None, "For example: Storm drain helpers."),
        "subtitle": (None, "One line under the title: what you may ask for."),
        "late_days": ("Remind the committee to record a request (days after)", None),
        "places": ("Where (optional)", "Separated by commas. Used when it asks after heavy rain."),
        "photo_required": ("A photo is needed to record what was done", None),
    },
}


class ActivityForm(forms.Form):
    title = forms.CharField(
        label="Title", max_length=svc.TITLE_MAX, help_text="For example: Lawn care 2027."
    )
    subtitle = forms.CharField(
        label="Subtitle",
        max_length=svc.SUBTITLE_MAX,
        required=False,
        help_text="One line under the title: who does what, and when.",
    )
    job_text = forms.CharField(
        label="What the job is",
        max_length=svc.JOB_MAX,
        required=False,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text="One point per line. Shown to volunteers before they sign up.",
    )
    places = forms.CharField(
        label="Places covered (optional)",
        max_length=svc.PLACES_MAX,
        required=False,
        help_text="Separated by commas, for example: Common lawn, Basin floor, Basin slopes. "
        "Volunteers check what they covered.",
    )
    committee = forms.ChoiceField(label="Run by")
    season_start = forms.DateField(
        label="First day", widget=forms.DateInput(attrs={"type": "date"})
    )
    season_end = forms.DateField(label="Last day", widget=forms.DateInput(attrs={"type": "date"}))
    turn_days = forms.IntegerField(label="Days in a turn", min_value=1, max_value=31, initial=7)
    fair_share_max = forms.IntegerField(
        label="Most turns each (optional)",
        min_value=1,
        max_value=svc.MAX_TURNS,
        required=False,
        help_text="So the work is shared. Leave empty for no limit.",
    )
    fair_share_until = forms.DateField(
        label="Until (optional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="After this day anyone may take any open turn.",
    )
    back_out_hours = forms.IntegerField(
        label="Back out until (hours before a turn)", min_value=0, max_value=720, initial=48
    )
    swap_hours = forms.IntegerField(
        label="Swap requests end (hours before a turn)", min_value=0, max_value=720, initial=24
    )
    open_alert_days = forms.IntegerField(
        label="Tell the committee when a turn is still open (days before)",
        min_value=0,
        max_value=60,
        initial=4,
    )
    late_days = forms.IntegerField(
        label="Tell the committee when a turn isn't marked done (days after)",
        min_value=0,
        max_value=30,  # the reminder job looks back 30 days
        initial=2,
    )
    photo_required = forms.BooleanField(
        label="A photo is needed to mark a turn done", required=False, initial=True
    )
    show_names = forms.BooleanField(
        label="Show volunteers' names to neighbors",
        required=False,
        initial=True,
        help_text="First name and last initial, only to neighbors who accepted the volunteer "
        "terms. Unchecked, neighbors see only Taken. You and the board always see full names.",
    )
    safety_net_days = forms.IntegerField(
        label="Tell the board when nothing is done for (days, optional)",
        min_value=1,
        max_value=365,
        required=False,
    )
    event = forms.ChoiceField(
        label="Part of a calendar event (optional)",
        required=False,
        help_text="The event's page then links to these shifts. For things to bring or do at "
        "a party, use the event's own volunteer list instead.",
    )
    rain_helpers = forms.IntegerField(
        label="Ask by itself after heavy rain: how many helpers (optional)",
        min_value=1,
        max_value=volunteer_calls.MAX_HELPERS,
        required=False,
        help_text="Heavy rain is more than the amount on an inspection plan. Leave empty to "
        "ask only when you choose to.",
    )

    def __init__(self, *args, user, kind=ActivityKind.TURNS, activity=None, locked=False, **kw):
        super().__init__(*args, **kw)
        self.kind = kind
        for key, kinds in svc.ONLY_FOR.items():
            if kind not in kinds:
                del self.fields[key]
        for key, (label, help_text) in KIND_WORDS.get(kind, {}).items():
            self.fields[key].label = label or self.fields[key].label
            self.fields[key].help_text = help_text or self.fields[key].help_text
        hidden = None
        self.events = svc.linkable_events(user) if kind == ActivityKind.SHIFTS else []
        if activity is not None and activity.event_id and activity.event not in self.events:
            self.events.insert(0, activity.event)  # already named, now past or canceled
            # Changed since to a committee's own: kept, but not named to a runner
            # who can't open it.
            readable = type(activity.event).objects.for_user(user)
            if not readable.filter(pk=activity.event_id).exists():
                hidden = activity.event_id
        if "event" in self.fields:
            self.fields["event"].choices = [("", "None")] + [
                (str(e.pk), f"{timezone.localtime(e.starts_at):%b %-d, %Y}: {e.title}")
                if e.pk != hidden
                else (str(e.pk), "An event you can't open")
                for e in self.events
            ]
        self.committees = svc.runnable_committees(user)
        choices = [(str(c.pk), c.name) for c in self.committees]
        if policy.can(user, "committee.manage"):
            choices.append(("", "The board"))
            # "The board" is the empty choice, so the field may be left empty.
            self.fields["committee"].required = False
        self.fields["committee"].choices = choices
        if locked and kind == ActivityKind.TURNS:
            for key in svc.FIXED_ONCE_OPEN:
                self.fields[key].disabled = True
                self.fields[key].help_text = "Fixed once the activity opened."

    def values(self) -> dict:
        d = dict(self.cleaned_data)
        pk = d.get("committee")
        d["committee"] = next((c for c in self.committees if str(c.pk) == pk), None)
        d["event"] = next((e for e in self.events if str(e.pk) == d.get("event")), None)
        return d


def _initial(activity) -> dict:
    out = {k: getattr(activity, k) for k in svc.ACTIVITY_FIELDS}
    out["committee"] = str(activity.committee_id or "")
    out["event"] = str(activity.event_id or "")
    return out


# --- Owner pages -------------------------------------------------------------------------------


@login_required
@require_GET
def volunteer(request):
    policy.require(request.user, "volunteer.view")
    user = request.user
    activities = [a for a in svc.activities_for(user) if a.state == ActivityState.OPEN]
    closed = [a for a in svc.activities_for(user) if a.state == ActivityState.CLOSED][:5]
    today = timezone.localdate()
    mine = [t for t in svc.my_turns(user) if t.ends_on >= today]
    return render(
        request,
        "operations/volunteering/volunteer.html",
        {
            "activities": activities,
            "closed": closed,
            "mine": mine,
            "my_shifts": volunteer_shifts.my_shifts(user),
            "on_lists": {
                a.pk
                for a in activities
                if a.kind == ActivityKind.ON_CALL and svc.on_backup_list(user, a)
            },
            "calls": volunteer_calls.waiting_for(user),
            "asked": svc.swaps_waiting_for(user),
            "accepted": svc.accepted(user),
            "can_take_part": svc.can_take_part(user),
            "can_run": policy.can(user, "volunteer.view_all"),
        },
    )


@login_required
@require_GET
def volunteer_activity(request, pk):
    user = request.user
    activity = svc.activity_for(user, pk)
    if activity.kind != ActivityKind.TURNS:
        return volunteer_kinds_views.activity_page(request, activity)
    season = svc.season_view(activity, user)
    _chips(season["rows"])
    accepted = svc.accepted(user)
    return render(
        request,
        "operations/volunteering/activity.html",
        {
            "activity": activity,
            "season": season,
            "accepted": accepted,
            "can_take_part": svc.can_take_part(user),
            "is_open": activity.state == ActivityState.OPEN,
            "on_backup": svc.on_backup_list(user, activity),
            "backup_count": len(svc.backups(activity)),
            "runs": svc.runs(user, activity),
            "board_side": season["board_side"],
        },
    )


@login_required
def volunteer_terms(request):
    policy.require(request.user, "volunteer.view")
    terms = svc.current_terms()
    if terms is None:
        raise Http404
    nxt = request.GET.get("next") or request.POST.get("next") or ""
    if not nxt.startswith("/volunteer/") or "//" in nxt:
        nxt = ""
    if request.method == "POST":
        try:
            svc.accept_terms(
                typed_name=request.POST.get("typed_name", ""),
                adult=request.POST.get("adult") == "1",
                agree=request.POST.get("agree") == "1",
                # A page without its version doesn't say which terms were read: refused (#309).
                version=request.POST.get("version") or "",
                actor=request.user,
                request=request,
            )
        except svc.VolunteerError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Thank you. You can sign up now.")
            return redirect(nxt or "volunteer")
    return render(
        request,
        "operations/volunteering/terms.html",
        {
            "terms": terms,
            "accepted": svc.accepted(request.user),
            "can_take_part": svc.can_take_part(request.user),
            "next": nxt,
        },
    )


@login_required
@require_POST
def volunteer_take(request, pk):
    turn = svc.turn_for(request.user, pk)
    if svc.accepted(request.user) is None and svc.can_take_part(request.user):
        return redirect(f"/volunteer/terms/?next=/volunteer/{turn.activity_id}/")
    try:
        svc.take(turn, actor=request.user, request=request)
        messages.success(
            request, "It's yours. You'll get a reminder a week before and the day before."
        )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", turn.activity_id)


@login_required
@require_GET
def volunteer_turn(request, pk):
    user = request.user
    turn = svc.turn_for(user, pk)
    activity = turn.activity
    season = svc.season_view(activity, user)
    _chips(season["rows"])
    row = next(r for r in season["rows"] if r["turn"].pk == turn.pk)
    pid = svc.person_id(user)
    mine = row["mine"]
    runs = svc.runs(user, activity)
    today = timezone.localdate()
    done = row["done"]
    show_detail = done is not None and (
        mine or season["board_side"] or done.person_id == pid or turn.holder_id == pid
    )
    done_photos = svc.photos_of(done) if show_detail else []
    now = timezone.now()
    my_others = [r for r in season["rows"] if r["mine"] and r["turn"].pk != turn.pk]
    trade_targets = [
        r
        for r in season["rows"]
        if r["turn"].holder_id
        and not r["mine"]
        and r["turn"].pk != turn.pk
        and now < svc.swap_until(r["turn"], activity)
        and not r["done"]  # a done turn keeps its holder (catch-up #309)
    ]
    offer = row["offer"]
    # The request page opens only for those svc.swap_for lets in: no link to a
    # named trade for a neighbor outside it (catch-up #309).
    offer_link = offer is not None and (
        (pid is not None and pid in (offer.asker_id, offer.target_person_id))
        or (
            offer.target_turn_id is None
            and offer.state == SwapState.WAITING
            and svc.can_take_part(user)
        )
        or season["board_side"]
    )
    return render(
        request,
        "operations/volunteering/turn.html",
        {
            "activity": activity,
            "turn": turn,
            "row": row,
            "offer_link": offer_link,
            "mine": mine,
            "runs": runs,
            "done": done,
            "done_photos": done_photos,
            "show_detail": show_detail,
            "swappable": activity.state == ActivityState.OPEN
            and now < svc.swap_until(turn, activity),
            "can_mark_done": done is None
            and (mine or runs)
            and turn.starts_on - datetime.timedelta(days=3) <= today,
            "can_back_out": mine and svc.can_back_out(turn, now),
            "back_out_until": svc.back_out_until(turn, activity),
            "can_swap": mine
            and activity.state == ActivityState.OPEN
            and now < svc.swap_until(turn, activity),
            "swap_until": svc.swap_until(turn, activity),
            "my_others": [
                r for r in my_others if now < svc.swap_until(r["turn"], activity) and not r["done"]
            ],
            "trade_targets": trade_targets,
            "offer": offer,
            "offer_mine": offer is not None and offer.asker_id == pid,
            "can_take_offer": offer is not None
            and activity.state == ActivityState.OPEN
            and done is None
            and offer.target_turn_id is None
            and offer.asker_id != pid
            and svc.can_take_part(user),
            "places": activity.places_list(),
            "heights": [c for c in GrassHeight.choices if c[0]],
            "accepted": svc.accepted(user),
            "today": today,
        },
    )


@login_required
def volunteer_done(request, pk):
    turn = svc.turn_for(request.user, pk)
    if request.method != "POST":
        return redirect(f"/volunteer/turns/{turn.pk}/#done")
    try:
        done_on = datetime.datetime.strptime(request.POST.get("done_on", ""), "%Y-%m-%d").date()
    except ValueError:
        done_on = None
    try:
        hours = int(request.POST.get("hours") or 0)
        mins = int(request.POST.get("minutes") or 0)
        minutes = hours * 60 + mins if (hours or mins) else None
    except ValueError:
        minutes = None
    try:
        svc.mark_done(
            turn,
            done_on=done_on,
            covered=request.POST.getlist("covered"),
            height=request.POST.get("height", ""),
            minutes=minutes,
            note=request.POST.get("note", ""),
            photos=request.FILES.getlist("photos"),
            actor=request.user,
            request=request,
        )
        messages.success(request, "Marked done. Thank you!")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_turn", turn.pk)


@login_required
@require_POST
def volunteer_back_out(request, pk):
    turn = svc.turn_for(request.user, pk)
    try:
        svc.back_out(turn, actor=request.user, request=request)
        messages.success(request, "You're off this turn. It is open again.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
        return redirect("volunteer_turn", turn.pk)
    return redirect("volunteer_activity", turn.activity_id)


@login_required
@require_POST
def volunteer_swap_ask(request, pk):
    turn = svc.turn_for(request.user, pk)
    target = None
    target_pk = request.POST.get("target_turn") or ""
    if target_pk:
        if not target_pk.isdigit():
            raise Http404
        target = svc.turn_for(request.user, int(target_pk))
    try:
        swap = svc.ask_swap(
            turn,
            target_turn=target,
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
        return redirect("volunteer_turn", turn.pk)
    messages.success(
        request,
        "Asked. Nothing changes unless they accept."
        if target
        else "Offered. Anyone who takes it gets the turn; until then it stays yours.",
    )
    return redirect("volunteer_swap", swap.pk)


@login_required
@require_GET
def volunteer_swap(request, pk):
    user = request.user
    swap = svc.swap_for(user, pk)
    activity = swap.turn.activity
    pid = svc.person_id(user)
    board_side = svc.sees_board_side(user, activity)
    now, until = timezone.now(), svc.answer_until(swap)
    live = swap.state == SwapState.WAITING and now < swap.ends_at
    return render(
        request,
        "operations/volunteering/swap.html",
        {
            "swap": swap,
            "activity": activity,
            "asker": "You"
            if swap.asker_id == pid
            else (
                swap.asker.display_name
                if board_side
                else (
                    svc.short_name(swap.asker)
                    if activity.show_names and svc.accepted(user)
                    else "A neighbor"
                )
            ),
            "is_asker": swap.asker_id == pid,
            "is_asked": swap.target_person_id is not None and swap.target_person_id == pid,
            "live": live,
            "until": until,
            "too_late": live and now >= until,
            "sign_up_open": activity.state == ActivityState.OPEN,
            "can_take_offer": live
            and activity.state == ActivityState.OPEN
            and swap.target_turn_id is None
            and swap.asker_id != pid
            and svc.can_take_part(user),
        },
    )


@login_required
@require_POST
def volunteer_swap_answer(request, pk):
    swap = svc.swap_for(request.user, pk)
    accept = request.POST.get("answer") == "accept"
    try:
        svc.answer_swap(swap, accept=accept, actor=request.user, request=request)
        messages.success(request, "Swapped. Both turns changed hands." if accept else "Declined.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", swap.turn.activity_id)


@login_required
@require_POST
def volunteer_offer_take(request, pk):
    swap = svc.swap_for(request.user, pk)
    if svc.accepted(request.user) is None and svc.can_take_part(request.user):
        return redirect(f"/volunteer/terms/?next=/volunteer/{swap.turn.activity_id}/")
    try:
        svc.take_offer(swap, actor=request.user, request=request)
        messages.success(request, "It's yours now. Thank you for helping out.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", swap.turn.activity_id)


@login_required
@require_POST
def volunteer_swap_withdraw(request, pk):
    swap = svc.swap_for(request.user, pk)
    try:
        svc.withdraw_swap(swap, actor=request.user, request=request)
        messages.success(request, "Withdrawn. The turn stays yours.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_turn", swap.turn_id)


def _take_off_list(request, activity):
    """The runners take someone off a help-when-needed list."""
    from operations import volunteer_calls

    raw = request.POST["off"].strip()
    try:
        if not (raw.isascii() and raw.isdigit() and len(raw) < 10):
            raise svc.VolunteerError("Choose who to take off the list.")
        volunteer_calls.remove_helper(
            activity, person_id=int(raw), actor=request.user, request=request
        )
        messages.success(request, "Taken off the list.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_manage", activity.pk)


@login_required
@require_POST
def volunteer_backup(request, pk):
    activity = svc.activity_for(request.user, pk)
    on_call = activity.kind == ActivityKind.ON_CALL
    if "off" in request.POST:
        return _take_off_list(request, activity)
    if (
        on_call
        and request.POST.get("leave") != "1"
        and svc.can_take_part(request.user)
        and svc.accepted(request.user) is None
    ):
        return redirect(f"/volunteer/terms/?next=/volunteer/{activity.pk}/")
    try:
        if request.POST.get("leave") == "1":
            svc.leave_backup(activity, actor=request.user, request=request)
            messages.success(
                request, "You're off the list." if on_call else "You're off the backup list."
            )
        else:
            svc.join_backup(activity, actor=request.user, request=request)
            messages.success(
                request,
                {
                    ActivityKind.ON_CALL: "You're on the list. We'll ask you when help is needed.",
                    ActivityKind.SHIFTS: "You're on the backup list. We'll ask you when a shift "
                    "needs people.",
                }.get(activity.kind, "You're on the backup list. We'll ask you when a turn opens."),
            )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", activity.pk)


@login_required
@require_GET
def volunteer_turn_ics(request, pk):
    """Your own turn as an .ics file for your calendar."""
    from comms import calendar_links

    turn = svc.turn_for(request.user, pk)
    if turn.holder_id is None or turn.holder_id != svc.person_id(request.user):
        raise Http404
    start = svc.starts_at(turn) + datetime.timedelta(hours=9)
    end = timezone.make_aware(datetime.datetime.combine(turn.ends_on, datetime.time(hour=18)))
    item = calendar_links.CalendarItem(
        uid=f"volunteer-turn-{turn.pk}@{calendar_links._host()}",
        title=f"Volunteer: {turn.activity.title}",
        starts_at=start,
        ends_at=end,
        place=turn.activity.places,
        join_url="",
        details="Your turn. Mark it done with a photo when you finish.",
        page_url=svc.link("volunteer_turn", turn.pk),
    )
    return calendar_links.ics_response(item)


@login_required
@require_GET
def volunteer_photo(request, pk, file_id):
    from documents import attachments

    done = svc.done_for(request.user, pk)
    return attachments.serve(request, done, file_id, inline=True)


# --- Committee and board pages -----------------------------------------------------------------


@login_required
@require_GET
def volunteer_board(request):
    user = request.user
    activities = svc.board_activities_for(user)
    shifts = volunteer_shifts.summary([a for a in activities if a.kind == ActivityKind.SHIFTS])
    calls = volunteer_calls.summary([a for a in activities if a.kind == ActivityKind.ON_CALL])
    rows = []
    for a in activities:
        turns = a.kind == ActivityKind.TURNS and a.state != ActivityState.DRAFT
        rows.append(
            {
                "activity": a,
                "season": svc.season_view(a, user) if turns else None,
                "shifts": shifts.get(a.pk),
                "calls": calls.get(a.pk),
            }
        )
    return render(
        request,
        "operations/volunteering/board.html",
        {
            "rows": rows,
            "can_create": policy.can(user, "volunteer.run")
            and bool(ActivityForm(user=user, kind=ActivityKind.TURNS).fields["committee"].choices),
            "can_adopt": policy.can(user, "volunteer.terms_adopt"),
            "terms": svc.current_terms(),
        },
    )


@login_required
def volunteer_new(request):
    policy.require(request.user, "volunteer.run")
    kind = request.POST.get("kind") or request.GET.get("kind") or ""
    if kind not in ActivityKind.values:
        kind = ActivityKind.TURNS if request.method == "POST" else None
    form = ActivityForm(request.POST or None, user=request.user, kind=kind or ActivityKind.TURNS)
    if not form.fields["committee"].choices:
        raise PermissionDenied("volunteer.run")
    if kind is None:
        return render(request, "operations/volunteering/choose_kind.html")
    if request.method == "POST" and form.is_valid():
        try:
            activity = svc.create_activity(
                values=form.values() | {"kind": kind}, actor=request.user, request=request
            )
        except svc.VolunteerError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Saved as a draft. Add its shifts, then open it for sign-up."
                if kind == ActivityKind.SHIFTS
                else "Saved as a draft. Check it, then open it for sign-up.",
            )
            return redirect("volunteer_manage", activity.pk)
    return render(
        request,
        "operations/volunteering/edit.html",
        {"form": form, "activity": None, "kind": kind, "kind_name": ActivityKind(kind).label},
    )


@login_required
def volunteer_edit(request, pk):
    activity = svc.activity_for(request.user, pk)
    svc.require_runs(request.user, activity)
    locked = activity.state != ActivityState.DRAFT
    form = ActivityForm(
        request.POST or None,
        user=request.user,
        kind=activity.kind,
        activity=activity,
        locked=locked,
        initial=_initial(activity),
    )
    if request.method == "POST" and form.is_valid():
        try:
            svc.edit_activity(activity, values=form.values(), actor=request.user, request=request)
        except svc.VolunteerError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Saved.")
            return redirect("volunteer_manage", activity.pk)
    return render(
        request, "operations/volunteering/edit.html", {"form": form, "activity": activity}
    )


@login_required
@require_GET
def volunteer_manage(request, pk):
    user = request.user
    activity = svc.activity_for(user, pk)
    if not svc.sees_board_side(user, activity):
        raise Http404
    if activity.kind != ActivityKind.TURNS:
        return volunteer_kinds_views.manage_page(request, activity)
    season = svc.season_view(activity, user) if activity.state != ActivityState.DRAFT else None
    if season:
        _chips(season["rows"])
    runs = svc.runs(user, activity)
    done_log = svc.done_log(activity)
    return render(
        request,
        "operations/volunteering/manage.html",
        {
            "activity": activity,
            "season": season,
            "runs": runs,
            "done_log": [(d, svc.photos_of(d)) for d in done_log],
            "volunteers": svc.volunteers(activity),
            "backups": svc.backups(activity),
            "changes": svc.changes(activity),
            "people": svc.assignable_people(activity) if runs else [],
            "can_announce": policy.can(user, "announcement.publish")
            and activity.state == ActivityState.OPEN,
            "today": timezone.localdate(),
        },
    )


@login_required
@require_POST
def volunteer_state(request, pk):
    activity = svc.activity_for(request.user, pk)
    try:
        svc.set_state(
            activity, state=request.POST.get("state", ""), actor=request.user, request=request
        )
        messages.success(request, "Saved.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_manage", activity.pk)


@login_required
@require_POST
def volunteer_assign(request, pk):
    turn = svc.turn_for(request.user, pk)
    svc.require_runs(request.user, turn.activity)
    person = None
    raw = request.POST.get("person") or ""
    if raw:
        if not raw.isdigit():
            raise Http404
        person = next((p for p in svc.assignable_people(turn.activity) if p.pk == int(raw)), None)
        if person is None:
            messages.error(request, "Choose someone who has accepted the volunteer terms.")
            return redirect("volunteer_manage", turn.activity_id)
    try:
        svc.assign(
            turn,
            person=person,
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
        messages.success(request, "Saved." if person else "Taken off. The turn is open.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_manage", turn.activity_id)


@login_required
def volunteer_terms_adopt(request):
    policy.require(request.user, "volunteer.terms_adopt")
    current = svc.current_terms()
    if request.method == "POST":
        try:
            svc.adopt_terms(
                title=request.POST.get("title", ""),
                summary=request.POST.get("summary", ""),
                body=request.POST.get("body", ""),
                actor=request.user,
                request=request,
            )
        except svc.VolunteerError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Adopted. Volunteers accept it before their next sign-up.")
            return redirect("volunteer_board")
    with system_access("volunteering: how many accepted the terms in force"):
        from operations.volunteering_models import VolunteerTermsAcceptance

        accepted_count = (
            VolunteerTermsAcceptance.objects.filter(terms=current)
            .values("person_id")
            .distinct()
            .count()
            if current
            else 0
        )
    return render(
        request,
        "operations/volunteering/terms_adopt.html",
        {"terms": current, "accepted_count": accepted_count, "post": request.POST},
    )
