"""Pages for shifts on a set date and help when needed (D-VOLUNTEER-KINDS,
optional feature "volunteering").

The activity's two pages (volunteers' and committee's) are opened by
``operations.volunteering_views``, which hands them over here by kind. Every
read and change goes through ``operations.volunteer_shifts``,
``volunteer_calls`` and ``volunteer_work`` (out of scope is 404).
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core import policy
from operations import volunteer_calls as calls_svc
from operations import volunteer_shifts as shifts_svc
from operations import volunteer_work as work_svc
from operations import volunteering as svc
from operations.volunteering_models import ActivityKind, ActivityState

SHIFT_TONES = {
    "open": ("warning", "Places left"),
    "full": ("success", "Full"),
    "now": ("info", "On now"),
    "over": ("neutral", "Over"),
    "recorded": ("success", "Done"),
    "canceled": ("neutral", "Canceled"),
}


# --- Forms -------------------------------------------------------------------------------------


def _date():
    return forms.DateInput(attrs={"type": "date"})


def _time():
    return forms.TimeInput(attrs={"type": "time"}, format="%H:%M")


class ShiftForm(forms.Form):
    day = forms.DateField(label="Day", widget=_date())
    start_time = forms.TimeField(label="Starts", widget=_time())
    end_time = forms.TimeField(label="Ends", widget=_time())
    people_needed = forms.IntegerField(
        label="People needed", min_value=1, max_value=shifts_svc.MAX_PEOPLE, initial=4
    )
    label = forms.CharField(
        label="What this shift does (optional)",
        max_length=shifts_svc.LABEL_MAX,
        required=False,
        help_text="For example: Setup, or Entrance beds.",
    )


class AskForm(forms.Form):
    what = forms.CharField(
        label="What do you need help with?",
        max_length=calls_svc.WHAT_MAX,
        help_text="One line. Everyone on the list gets it by email.",
    )
    needed_on = forms.DateField(label="Day", widget=_date())
    needed_time = forms.TimeField(label="Time (optional)", required=False, widget=_time())
    helpers_needed = forms.IntegerField(
        label="Helpers needed", min_value=1, max_value=calls_svc.MAX_HELPERS, initial=2
    )
    place = forms.CharField(
        label="Where (optional)", max_length=calls_svc.PLACE_MAX, required=False
    )
    details = forms.CharField(
        label="Details (optional)",
        max_length=calls_svc.DETAILS_MAX,
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text="Shown on the request's page, to the people on the list. Leave out anything "
        "private about a home.",
    )


# --- An activity's pages -----------------------------------------------------------------------


def _shared(request, activity) -> dict:
    user = request.user
    return {
        "activity": activity,
        "runs": svc.runs(user, activity),
        "board_side": svc.sees_board_side(user, activity),
        "is_open": activity.state == ActivityState.OPEN,
        "can_take_part": svc.can_take_part(user),
        "accepted": svc.accepted(user),
        "on_list": svc.on_backup_list(user, activity),
        "today": timezone.localdate(),
    }


def _event(user, activity):
    """The calendar event the shifts belong to, when this reader may open it."""
    from comms.models import Event

    if not activity.event_id:
        return None
    return Event.objects.for_user(user).filter(pk=activity.event_id).first()


def _shift_rows(activity, user) -> list[dict]:
    rows = shifts_svc.shift_rows(activity, user)
    for r in rows:
        r["tone"], r["state_label"] = SHIFT_TONES[r["state"]]
        if r["state"] == "open" and r["shift"].people_needed > 0:
            r["state_label"] = f"{r['left']} place{'' if r['left'] == 1 else 's'} left"
    return rows


def activity_page(request, activity):
    """The volunteers' page of a shift or help-when-needed activity."""
    user = request.user
    context = _shared(request, activity)
    if activity.kind == ActivityKind.SHIFTS:
        rows = _shift_rows(activity, user)
        ahead = [r for r in rows if r["state"] in ("open", "full", "now")]
        event = _event(user, activity)
        context |= {
            "rows": ahead,
            "earlier": [r for r in rows if r not in ahead],
            "event": event if event is not None and not event.cancelled else None,
            "event_canceled": activity.event_id is not None and activity.event.cancelled,
            "backup_count": len(svc.backups(activity)),
        }
        return render(request, "operations/volunteering/shift_activity.html", context)
    waiting = [
        calls_svc.call_view(c, user)
        for c in calls_svc.calls(activity, live=True)
        if calls_svc.may_read(user, c)
    ]
    context |= {"calls": waiting, "helper_count": len(svc.backups(activity))}
    return render(request, "operations/volunteering/call_activity.html", context)


def manage_page(request, activity, *, form=None, status=200):
    """The committee's page. The caller checked that the reader may see it."""
    user = request.user
    context = _shared(request, activity)
    context |= {
        "form": form,
        "log": work_svc.log(activity),
        "people": svc.assignable_people(activity) if context["runs"] else [],
        "backups": svc.backups(activity),
        "can_announce": policy.can(user, "announcement.publish") and context["is_open"],
    }
    if activity.kind == ActivityKind.SHIFTS:
        rows = _shift_rows(activity, user)
        ahead = [r for r in rows if r["ahead"]]
        context |= {
            "rows": rows,
            "form": form or ShiftForm(),
            "taken": sum(r["taken"] for r in ahead),
            "needed": sum(r["shift"].people_needed for r in ahead),
            "short": [r for r in ahead if r["left"]],
            "to_record": [r for r in rows if r["can_record"]],
            "event": _event(user, activity),
        }
        template = "operations/volunteering/shift_manage.html"
    else:
        context |= {
            "form": form or AskForm(initial={"needed_on": timezone.localdate()}),
            "live": [calls_svc.call_view(c, user) for c in calls_svc.calls(activity, live=True)],
            "earlier": calls_svc.calls(activity, live=False),
            "rain_ready": calls_svc.rain_ready() if activity.rain_helpers else False,
        }
        template = "operations/volunteering/call_manage.html"
    return render(request, template, context, status=status)


def _to_terms(request, activity_id):
    """Someone who may take part but has not accepted the terms reads them first."""
    if svc.can_take_part(request.user) and svc.accepted(request.user) is None:
        return redirect(f"/volunteer/terms/?next=/volunteer/{activity_id}/")
    return None


# --- Shifts ------------------------------------------------------------------------------------


@login_required
@require_POST
def volunteer_shift_join(request, pk):
    shift = shifts_svc.shift_for(request.user, pk)
    terms = _to_terms(request, shift.activity_id)
    if terms is not None:
        return terms
    try:
        shifts_svc.join(shift, actor=request.user, request=request)
        days = (shift.day - timezone.localdate()).days
        reminder = ""
        if days > 7:
            reminder = " You'll get a reminder a week before and the day before."
        elif days > 1:
            reminder = " You'll get a reminder the day before."
        messages.success(request, "You're signed up." + reminder)
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", shift.activity_id)


@login_required
@require_POST
def volunteer_shift_leave(request, pk):
    shift = shifts_svc.shift_for(request.user, pk)
    try:
        if shifts_svc.leave(shift, actor=request.user, request=request):
            messages.success(request, "You're off this shift. Your place is open again.")
        else:
            messages.success(
                request, "Thank you for telling us. The people running it will take you off."
            )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_activity", shift.activity_id)


@login_required
@require_GET
def volunteer_shift_ics(request, pk):
    """Your own shift as an .ics file for your calendar."""
    from comms import calendar_links

    shift = shifts_svc.shift_for(request.user, pk)
    pid = svc.person_id(request.user)
    on = pid is not None and any(p.person_id == pid for p in shifts_svc.people_on(shift))
    if not on or shift.canceled_at:
        raise Http404
    item = calendar_links.CalendarItem(
        uid=f"volunteer-shift-{shift.pk}@{calendar_links._host()}",
        title=f"Volunteer: {shift.activity.title}",
        starts_at=shifts_svc.starts_at(shift),
        ends_at=shifts_svc.ends_at(shift),
        place=shift.activity.places,
        join_url="",
        details=shift.label or "Your volunteer shift.",
        page_url=svc.link("volunteer_activity", shift.activity_id),
    )
    return calendar_links.ics_response(item)


@login_required
@require_POST
def volunteer_shift_new(request, pk):
    activity = svc.activity_for(request.user, pk)
    svc.require_runs(request.user, activity)
    if activity.kind != ActivityKind.SHIFTS:
        raise Http404
    form = ShiftForm(request.POST)
    if form.is_valid():
        try:
            shift = shifts_svc.add_shift(
                activity, values=form.cleaned_data, actor=request.user, request=request
            )
        except svc.VolunteerError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, f"Added: {shifts_svc.when(shift)}.")
            return redirect("volunteer_manage", activity.pk)
    return manage_page(request, activity, form=form, status=400)


def _still_ahead(shift) -> bool:
    shift.refresh_from_db()
    return shift.canceled_at is None and shifts_svc.starts_at(shift) > timezone.now()


def _run_shift(request, pk):
    shift = shifts_svc.shift_for(request.user, pk)
    svc.require_runs(request.user, shift.activity)
    return shift


@login_required
def volunteer_shift_edit(request, pk):
    shift = _run_shift(request, pk)
    initial = {k: getattr(shift, k) for k in shifts_svc.SHIFT_FIELDS}
    form = ShiftForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            shifts_svc.edit_shift(
                shift, values=form.cleaned_data, actor=request.user, request=request
            )
        except svc.VolunteerError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Saved.")
            return redirect("volunteer_manage", shift.activity_id)
        if not _still_ahead(shift):  # the form is gone from the page: say why here
            messages.error(request, " ".join(form.non_field_errors()))
            return redirect("volunteer_shift_edit", shift.pk)
    row = next(r for r in _shift_rows(shift.activity, request.user) if r["shift"].pk == shift.pk)
    on = {p.person_id for p in row["places"]}
    me = svc.person_id(request.user)
    # (id, name, checked): someone who said they can't make it starts unchecked.
    row["people_choices"] = [
        (p.person_id, p.person.display_name, p.asked_off_at is None) for p in row["places"]
    ]
    row["offer_me"] = me is not None and me not in on
    return render(
        request,
        "operations/volunteering/shift_edit.html",
        {
            "activity": shift.activity,
            "shift": shift,
            "row": row,
            "when": shifts_svc.when(shift),
            "form": form,
            "people": [p for p in svc.assignable_people(shift.activity) if p.pk not in on],
            "today": timezone.localdate(),
        },
    )


@login_required
@require_POST
def volunteer_shift_cancel(request, pk):
    shift = _run_shift(request, pk)
    told = shifts_svc.ends_at(shift) > timezone.now() and bool(shifts_svc.people_on(shift))
    try:
        shifts_svc.cancel_shift(
            shift, note=request.POST.get("note", ""), actor=request.user, request=request
        )
        messages.success(
            request,
            "Canceled. The people signed up are being told by email." if told else "Canceled.",
        )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_manage", shift.activity_id)


def _number(raw) -> int | None:
    raw = (raw or "").strip()
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else None


@login_required
@require_POST
def volunteer_shift_person(request, pk):
    """Put someone on a shift, or take someone off."""
    shift = _run_shift(request, pk)
    try:
        off = _number(request.POST.get("off"))
        if off is not None:
            shifts_svc.take_off(shift, person_id=off, actor=request.user, request=request)
            messages.success(request, "Taken off.")
        else:
            wanted = _number(request.POST.get("person"))
            people = svc.assignable_people(shift.activity)
            person = next((p for p in people if p.pk == wanted), None)
            if person is None:
                raise svc.VolunteerError("Choose someone who has accepted the volunteer terms.")
            shifts_svc.add_person(shift, person=person, actor=request.user, request=request)
            messages.success(request, "Added.")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_shift_edit", shift.pk)


# --- The work record ---------------------------------------------------------------------------


def _work_values(request) -> dict:
    """The posted record form, for ``volunteer_work.file_record``."""
    post = request.POST
    hours, minutes = _number(post.get("hours")) or 0, _number(post.get("minutes")) or 0
    try:
        done_on = forms.DateField(required=False).clean(post.get("done_on"))
    except forms.ValidationError:
        done_on = None
    return {
        "helper_ids": [n for n in map(_number, post.getlist("helpers")) if n is not None],
        "include_me": post.get("include_me") == "1",
        "done_on": done_on,
        "minutes": hours * 60 + minutes or None,
        "note": post.get("note", ""),
        "photos": request.FILES.getlist("photos"),
        "actor": request.user,
        "request": request,
    }


@login_required
@require_POST
def volunteer_shift_record(request, pk):
    shift = _run_shift(request, pk)
    try:
        work_svc.file_record(shift=shift, **_work_values(request))
        messages.success(request, "Recorded. Thank you!")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
        return redirect("volunteer_shift_edit", shift.pk)
    return redirect("volunteer_manage", shift.activity_id)


@login_required
@require_POST
def volunteer_call_done(request, pk):
    call = calls_svc.call_for(request.user, pk)
    try:
        work_svc.file_record(call=call, **_work_values(request))
        messages.success(request, "Recorded. Thank you!")
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_call", call.pk)


@login_required
@require_GET
def volunteer_work_photo(request, pk, file_id):
    from documents import attachments

    record = work_svc.record_for(request.user, pk)
    return attachments.serve(request, record, file_id, inline=True)


# --- Help when needed --------------------------------------------------------------------------


def _helper_choices(call, user, view, pid) -> list[tuple]:
    """(id, name, checked): who said they were coming; for the runners also the
    rest of the list, since someone may have come without answering."""
    yes = [a.person for a in calls_svc.coming(call)]
    out = [(p.pk, svc.shown_name(p, pid, view["board_side"]), True) for p in yes]
    if svc.runs(user, call.activity):
        known = {p.pk for p in yes} | {pid}
        out += [
            (p.pk, p.display_name, False)
            for p in calls_svc.helpers(call.activity)
            if p.pk not in known
        ]
    return out


@login_required
@require_GET
def volunteer_call(request, pk):
    user = request.user
    call = calls_svc.call_for(user, pk)
    view = calls_svc.call_view(call, user)
    work = work_svc.of_call(call)
    pid = svc.person_id(user)
    if work is not None:
        board_side = view["board_side"]
        helped = pid is not None and any(p.pk == pid for p in work["helpers"])
        names = svc.names_for(user, call.activity)
        work["names"] = (
            [svc.shown_name(p, pid, board_side) for p in work["helpers"]] if names else []
        )
        work["full"] = board_side or helped  # the note and the photos
    return render(
        request,
        "operations/volunteering/call.html",
        {
            "activity": call.activity,
            "call": call,
            "view": view,
            "work": work,
            "when": calls_svc.when(call),
            "runs": svc.runs(user, call.activity),
            "choices": _helper_choices(call, user, view, pid) if view["can_record"] else [],
            "offer_me": svc.runs(user, call.activity) and not view["i_come"],
            "today": timezone.localdate(),
        },
    )


@login_required
@require_POST
def volunteer_call_answer(request, pk):
    call = calls_svc.call_for(request.user, pk)
    come = request.POST.get("answer") == "yes"
    terms = _to_terms(request, call.activity_id) if come else None
    if terms is not None:
        return terms
    try:
        calls_svc.answer(call, come=come, actor=request.user, request=request)
        messages.success(
            request, "Thank you! You're down to help." if come else "Got it: not this time."
        )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_call", call.pk)


@login_required
@require_POST
def volunteer_ask(request, pk):
    activity = svc.activity_for(request.user, pk)
    svc.require_runs(request.user, activity)
    if activity.kind != ActivityKind.ON_CALL:
        raise Http404
    form = AskForm(request.POST)
    if form.is_valid():
        try:
            call = calls_svc.ask(activity, actor=request.user, request=request, **form.cleaned_data)
        except svc.VolunteerError as exc:
            form.add_error(None, str(exc))
        else:
            asked = len(calls_svc.helpers(activity))
            if asked:
                people = "1 person" if asked == 1 else f"{asked} people"
                messages.success(request, f"Asked. We are emailing {people} on the list.")
            else:
                messages.warning(request, "Saved, but nobody is on the list to ask yet.")
            return redirect("volunteer_call", call.pk)
        activity.refresh_from_db()
        if activity.state != ActivityState.OPEN:  # the form is gone from the page
            messages.error(request, " ".join(form.non_field_errors()))
            return redirect("volunteer_manage", activity.pk)
    return manage_page(request, activity, form=form, status=400)


@login_required
@require_POST
def volunteer_call_cancel(request, pk):
    call = calls_svc.call_for(request.user, pk)
    svc.require_runs(request.user, call.activity)
    told = call.needed_on >= timezone.localdate() and bool(calls_svc.coming(call))
    try:
        calls_svc.cancel(
            call, note=request.POST.get("note", ""), actor=request.user, request=request
        )
        messages.success(
            request,
            "Canceled. The people who were coming are being told by email."
            if told
            else "Canceled.",
        )
    except svc.VolunteerError as exc:
        messages.error(request, str(exc))
    return redirect("volunteer_manage", call.activity_id)
