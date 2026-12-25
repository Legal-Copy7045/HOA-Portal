"""Event page with RSVPs and volunteer sign-ups (comms.rsvp)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from audit.services import record_event
from comms import event_types, rsvp
from comms.models import Event, RsvpAnswer, VolunteerSlot
from core import policy
from core.lists import csv_response


class RsvpSettingsForm(forms.Form):
    enabled = forms.BooleanField(label="Take RSVPs for this event", required=False)
    cap = forms.IntegerField(
        label="Headcount limit (everyone coming)",
        min_value=1,
        max_value=10_000,
        required=False,
        help_text="Leave empty for no limit. Kids count too.",
    )
    deadline = forms.DateTimeField(
        label="Answers close",
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        help_text="Leave empty to close when the event starts.",
    )
    remind = forms.BooleanField(
        label="Email a reminder the day before to people going", required=False
    )


class SlotForm(forms.Form):
    title = forms.CharField(
        label="What volunteers will do", max_length=200, help_text='For example "Bring a dessert".'
    )
    capacity = forms.IntegerField(label="People needed", min_value=1, max_value=500, initial=1)


def _event(request, pk) -> Event:
    return get_object_or_404(Event.objects.for_user(request.user), pk=pk)


def _require_manage(request, event) -> None:
    """The board or manager, or the members of the committee running this
    Social event (0.72.0); anyone else is refused."""
    if not rsvp.can_manage(request.user, event):
        raise PermissionDenied("event.rsvp_manage")


def _settings_initial(event: Event) -> dict:
    deadline = event.rsvp_deadline
    return {
        "enabled": event.rsvp_enabled,
        "cap": event.rsvp_cap,
        "deadline": timezone.localtime(deadline).strftime("%Y-%m-%dT%H:%M") if deadline else None,
        "remind": event.rsvp_remind,
    }


def _render(
    request,
    event,
    *,
    settings_form=None,
    slot_form=None,
    bring_form=None,
    assign_form=None,
    rsvp_post=None,
    status=200,
):
    user = request.user
    mine = rsvp.own_answer(event, user)
    can_answer = policy.can(user, "event.rsvp")
    can_manage = rsvp.can_manage(user, event)
    names_ok = rsvp.can_see_names(user, event)
    meeting = _meeting_for(event, user)
    household = _household_context(request, event, can_answer, rsvp_post)
    context = {
        "e": event,
        "mine": mine,
        "counts": rsvp.counts(event) if event.rsvp_enabled else None,
        "slots": rsvp.slots_for(event, user),
        "is_open": not event.cancelled and timezone.now() < event.answers_close_at,
        "can_answer": can_answer,
        "can_manage": can_manage,
        "settings_form": settings_form or RsvpSettingsForm(initial=_settings_initial(event)),
        "slot_form": slot_form or SlotForm(),
        "names": rsvp.answers_with_names(event, user) if names_ok and event.rsvp_enabled else None,
        "head": rsvp.head_count(event, user) if names_ok and event.rsvp_enabled else None,
        "household": household,
        "answer_choices": RsvpAnswer.choices,
        "names_ok": names_ok,
        "meeting": meeting,
        "type": event_types.for_event(event, meeting),
        "cal": _calendar_menu(event, meeting),
        "committee_change": _committee_change(user, event),
        # The board's "Cancel this event" is here, never on the calendar's
        # card (owner 2026-12-07); a meeting is canceled from its own page.
        "can_cancel": _can_cancel(user, event),
        "volunteer_shifts": _volunteer_shifts(request, event),
    }
    context.update(_social_context(request, event, bring_form=bring_form, assign=assign_form))
    return render(request, "comms/event_detail.html", context, status=status)


def _volunteer_shifts(request, event) -> list:
    """Open volunteer shift activities that belong to this event (D-VOLUNTEER-KINDS)."""
    from core import features

    if event.cancelled or not features.enabled("volunteering", request):
        return []
    if not policy.can(request.user, "volunteer.view"):
        return []
    from operations.volunteering import activities_of_event

    return activities_of_event(event)


def _can_cancel(user, event) -> bool:
    if event.cancelled or not policy.can(user, "calendar.manage"):
        return False
    from governance.services import meeting_event_ids

    return event.pk not in meeting_event_ids()


def _household_context(request, event, can_answer: bool, posted=None) -> dict | None:
    """The viewer's household on the RSVP form (0.77.0): its people with
    logins (each answer on one line), its counts of people not in the
    portal, and who changed it last. ``posted``: the form as sent, shown
    again with the refusal."""
    if not (can_answer and event.rsvp_enabled):
        return None
    homes = rsvp.households_for(request.user, event)
    if not homes:
        return None
    wanted = (posted or {}).get("household") or request.GET.get("household")
    home = next((h for h in homes if h.key == wanted), homes[0])
    extras = rsvp.initial_extras(home)
    answers = {m.person_id: m.answer for m in home.answering}
    if posted is not None:
        for field_name, _label in rsvp.EXTRA_FIELDS:
            extras[field_name] = posted.get(field_name, extras[field_name])
        for member in home.answering:
            answers[member.person_id] = posted.get(_answer_field(member), "")
    people = [
        {
            "member": m,
            "field": _answer_field(m),
            "value": answers.get(m.person_id) or "",
        }
        for m in home.answering
    ]
    return {
        "home": home,
        "homes": homes,
        "people": people,
        "extras": [(f, label, extras[f]) for f, label in rsvp.EXTRA_FIELDS],
        "extra_max": rsvp.RSVP_EXTRA_MAX,
        "last": rsvp.last_changed(home),
        "answered": any(m.row for m in home.answering),
        # "Cancel our RSVP" while anyone is still going or may come.
        "cancellable": any(m.row and m.row.answer != "not_going" for m in home.answering),
        "together": len(home.answering) > 1,
        # Only people with a login of their own are emailed a change.
        "emails_others": any(m.has_login and not m.is_me for m in home.answering),
        "not_answering": home.not_answering,
        "error": (posted or {}).get("_error"),
    }


def _answer_field(member) -> str:
    return "answer" if member.is_me else f"answer_{member.person_id}"


def _committee_change(user, event) -> bool:
    """A member of the committee that owns this committee-only event may
    change it (the change page), until it starts."""
    from governance.services import can_work_in_committee

    return bool(
        event.committee_id
        and event.hosted_by_id is None
        and not event.cancelled
        and event.starts_at > timezone.now()
        and can_work_in_committee(user, event.committee)
    )


def _social_context(request, event, *, bring_form=None, assign=None) -> dict:
    """A Social event a committee runs (0.72.0): the bring list, and the
    committee's own controls for its members."""
    from comms import social
    from comms.bring_views import BringForm, WantForm, assign_form

    if event.hosted_by_id is None:
        return {"social": None}
    user = request.user
    runs = social.can_manage_event(user, event)
    for_others = social.may_add_for_others(user, event)
    is_open = social.bring_open(event)
    can_bring = (policy.can(user, "event.bring") or for_others) and is_open
    form = bring_form or BringForm(
        owners=social.owners_to_name(event, user) if for_others else [],
        can_self=policy.can(user, "event.bring"),
    )
    wants = social.wants_for(event, user)
    bring = social.bring_list(event, user)
    return {
        "social": {
            "committee": event.hosted_by,
            "runs": runs,
            "bring": bring,
            # Lines for no wanted item ("I'll bring something else"): the
            # wanted items' sign-ups are rows of the sheet itself.
            "others": social.group_others(
                [r for r in bring if r.line.want_id is None], user, event
            ),
            "sees_homes": social.can_see_names(user, event),
            "wants": wants,
            "still_needed": sum(1 for w in wants if w.left),
            "can_print": runs,
            "want_form": WantForm() if runs else None,
            "bring_open": is_open,
            "can_bring": can_bring,
            "for_others": for_others,
            "can_self": policy.can(user, "event.bring"),
            "bring_form": form if can_bring else None,
            "may_message": policy.roles_for(user).person_id is not None
            and policy.can(user, "event.bring"),
            # Owner 2026-12-07: the committee asks a home to bring something.
            "assign_form": assign if assign is not None else assign_form(event, user, wants=wants),
            # What the committee asked the viewer's own home to bring.
            "asked_of_us": [r for r in bring if r.ours and r.asked],
        }
    }


def _calendar_menu(event, meeting) -> dict:
    """Add to calendar: an event a meeting made is added as the meeting
    (the same entry as from the meeting page)."""
    from django.urls import reverse

    from comms import calendar_links

    if meeting is not None:
        item = calendar_links.item_for_meeting(meeting)
        return calendar_links.menu(item, reverse("meeting_ics", args=[meeting.pk]))
    item = calendar_links.item_for_event(event)
    return calendar_links.menu(item, reverse("event_ics", args=[event.pk]))


def _meeting_for(event, user):
    """The meeting behind this event (made by governance), to link to it."""
    from governance.services import meeting_for_event

    return meeting_for_event(event, user)


@login_required
@require_GET
def event_detail(request, pk):
    policy.require(request.user, "calendar.view")
    return _render(request, _event(request, pk))


@login_required
@require_POST
def event_rsvp(request, pk):
    """Save the household's RSVP (0.77.0): the viewer's own answer
    ("answer"), the answers of the others in their household with a login
    ("answer_<person>"), and the counts of people not in the portal. Anyone
    outside the viewer's household, or a home that is not theirs, is 404."""
    policy.require(request.user, "event.rsvp")
    event = _event(request, pk)
    post = request.POST
    homes = rsvp.households_for(request.user, event)
    key = post.get("household") or (homes[0].key if homes else "")
    try:
        if not homes:
            # Nobody with event.rsvp lacks a home today; kept as the old
            # single-person path should a role change mid-request.
            rsvp.answer(event, answer=post.get("answer", ""), actor=request.user, request=request)
        elif post.get("cancel"):
            rsvp.cancel_household(event, household=key, actor=request.user, request=request)
            messages.success(request, "Your RSVP is canceled: Not going.")
            return redirect(reverse("event_detail", args=[event.pk]) + "#rsvp")
        else:
            answers = {}
            home = next((h for h in homes if h.key == key), None)
            if home is None:
                raise PermissionDenied("household")
            me = policy.roles_for(request.user).person_id
            if post.get("answer"):
                answers[me] = post["answer"]
            for name, value in post.items():
                if name.startswith("answer_"):
                    pid = name.removeprefix("answer_")
                    if not pid.isdigit() or len(pid) > 12:
                        raise PermissionDenied("household_member")
                    answers[int(pid)] = value
            rsvp.save_household(
                event,
                household=key,
                answers=answers,
                adults=post.get("adults", 0),
                kids=post.get("kids", 0),
                under5=post.get("under5", 0),
                actor=request.user,
                request=request,
            )
    except rsvp.RsvpError as exc:
        posted = dict(post.items())
        posted["_error"] = str(exc)
        return _render(request, event, rsvp_post=posted)
    except PermissionDenied as exc:
        raise Http404 from exc
    messages.success(request, "Thanks, your RSVP is saved.")
    return redirect(reverse("event_detail", args=[event.pk]) + "#rsvp")


@login_required
@require_GET
def event_headcount_pdf(request, pk):
    """The head count per household, printed (0.77.0): the committee
    running the event and the board. Out of scope is 404."""
    from comms import event_pdf

    event = _event(request, pk)
    if not event.rsvp_enabled or not rsvp.can_see_names(request.user, event):
        raise Http404
    rows = rsvp.head_count(event, request.user)
    data = event_pdf.head_count_pdf(event, rows, rsvp.tally(event))
    record_event(
        "event.headcount_printed",
        actor=request.user,
        request=request,
        target=event,
        metadata={"households": len(rows)},
    )
    return event_pdf.response(data, f"event-{event.pk}-head-count.pdf")


@login_required
@require_POST
def event_rsvp_settings(request, pk):
    event = _event(request, pk)
    _require_manage(request, event)
    form = RsvpSettingsForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            rsvp.save_settings(
                event,
                enabled=data["enabled"],
                cap=data["cap"],
                # Guests per person (before 0.77.0) stay as they were; the
                # household's counts replace them on the page.
                max_guests=event.rsvp_max_guests,
                deadline=data["deadline"],
                remind=data["remind"],
                actor=request.user,
                request=request,
            )
        except rsvp.RsvpError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "RSVP settings saved.")
            return redirect("event_detail", pk=event.pk)
    return _render(request, event, settings_form=form)


@login_required
@require_POST
def event_slot_add(request, pk):
    event = _event(request, pk)
    _require_manage(request, event)
    form = SlotForm(request.POST)
    if form.is_valid():
        try:
            rsvp.add_slot(
                event,
                title=form.cleaned_data["title"],
                capacity=form.cleaned_data["capacity"],
                actor=request.user,
                request=request,
            )
        except rsvp.RsvpError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Volunteer slot added.")
            return redirect("event_detail", pk=event.pk)
    return _render(request, event, slot_form=form)


@login_required
@require_POST
def event_slot_action(request, pk, action):
    slot = get_object_or_404(VolunteerSlot, pk=pk)
    # The slot's event must be visible to this person; otherwise 404.
    event = _event(request, slot.event_id)
    try:
        if action == "join":
            policy.require(request.user, "event.rsvp")
            rsvp.sign_up(slot, actor=request.user, request=request)
            messages.success(request, "You are signed up. Thank you!")
        elif action == "leave":
            policy.require(request.user, "event.rsvp")
            rsvp.leave(slot, actor=request.user, request=request)
            messages.success(request, "You have left that slot.")
        elif action == "remove":
            _require_manage(request, event)
            rsvp.remove_slot(slot, actor=request.user, request=request)
            messages.success(request, "Slot removed.")
        else:
            raise Http404
    except rsvp.RsvpError as exc:
        messages.error(request, str(exc))
    return redirect("event_detail", pk=event.pk)


@login_required
@require_GET
def event_rsvp_export(request, pk):
    event = _event(request, pk)
    if not rsvp.can_see_names(request.user, event):
        raise PermissionDenied("event.rsvp_names")
    header, rows = rsvp.export_rows(event, request.user)
    return csv_response(request, f"event-{event.pk}-rsvps", header, rows, audit_kind="event_rsvps")
