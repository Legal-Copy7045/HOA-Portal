"""Bring lists on Social events (owner 2026-12-04, 0.72.0; comms.social).

Out of scope is 404: an event this person cannot see, a line on such an
event, or a step the service refuses as not theirs (another person's line,
naming someone else without being on the committee running the event)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from comms import social
from comms.models import Event
from core import policy


class BringForm(forms.Form):
    item = forms.CharField(
        label="What you are bringing",
        max_length=social.BRING_ITEM_MAX,
        help_text='For example "Beer" or "Folding chairs".',
    )
    quantity = forms.IntegerField(
        label="How many",
        min_value=1,
        max_value=social.WANT_QUANTITY_MAX,
        initial=1,
        required=False,
        widget=forms.NumberInput(attrs={"class": "qty", "inputmode": "numeric"}),
    )
    note = forms.CharField(
        label="Note",
        max_length=social.BRING_NOTE_MAX,
        required=False,
        help_text='Optional, for example "cases" or "the big blue one".',
    )
    person = forms.TypedChoiceField(
        label="Who is bringing it",
        coerce=int,
        required=False,
        empty_value=None,
        help_text="Committee members only: someone who told you they will bring it. "
        'The list shows "added by" you.',
    )

    def __init__(self, *args, owners=(), can_self=True, **kwargs):
        super().__init__(*args, **kwargs)
        if owners:
            first = ("", "Me") if can_self else ("", "Choose who")
            self.fields["person"].choices = [first] + [(p.pk, p.display_name) for p in owners]
            self.fields["person"].required = not can_self
        else:
            del self.fields["person"]


class BringChangeForm(forms.Form):
    item = forms.CharField(max_length=social.BRING_ITEM_MAX)
    note = forms.CharField(max_length=social.BRING_NOTE_MAX, required=False)
    quantity = forms.IntegerField(min_value=1, max_value=social.WANT_QUANTITY_MAX, required=False)


class WantForm(forms.Form):
    item = forms.CharField(max_length=social.BRING_ITEM_MAX)
    needed = forms.IntegerField(min_value=1, max_value=social.WANT_QUANTITY_MAX, initial=1)


class WantSignupForm(forms.Form):
    quantity = forms.IntegerField(min_value=1, max_value=social.WANT_QUANTITY_MAX, initial=1)
    note = forms.CharField(max_length=social.BRING_NOTE_MAX, required=False)
    person = forms.IntegerField(required=False)


def _event(request, pk) -> Event:
    return get_object_or_404(Event.objects.for_user(request.user), pk=pk)


@login_required
@require_POST
def event_bring_add(request, pk):
    from comms.rsvp_views import _render

    event = _event(request, pk)
    if event.hosted_by_id is None:
        raise Http404
    owners = social.owners_to_name(event, request.user)
    form = BringForm(request.POST, owners=owners, can_self=policy.can(request.user, "event.bring"))
    if form.is_valid():
        person = None
        chosen = form.cleaned_data.get("person")
        if chosen:
            person = next((p for p in owners if p.pk == chosen), None)
            if person is None:
                raise Http404
        try:
            social.add_bring_item(
                event,
                item=form.cleaned_data["item"],
                note=form.cleaned_data.get("note") or "",
                quantity=form.cleaned_data.get("quantity") or 1,
                person=person,
                actor=request.user,
                request=request,
            )
        except social.SocialError as exc:
            form.add_error(None, str(exc))
        except PermissionDenied as exc:
            raise Http404 from exc
        else:
            messages.success(request, "Added to the bring list.")
            return redirect("event_detail", pk=event.pk)
    return _render(request, event, bring_form=form, status=400)


@login_required
@require_POST
def event_bring_action(request, pk, action):
    line = social.line_for_user(pk, request.user)
    if action not in ("change", "remove") or not social.can_change_line(request.user, line):
        raise Http404  # another person's line, or a closed list: not this person's to change
    try:
        if action == "change":
            form = BringChangeForm(request.POST)
            if not form.is_valid():
                messages.error(
                    request,
                    f"Write what is being brought (up to {social.BRING_ITEM_MAX} characters) "
                    f"and a note of up to {social.BRING_NOTE_MAX}.",
                )
                return redirect("event_detail", pk=line.event_id)
            social.change_bring_item(
                line,
                item=form.cleaned_data["item"],
                note=form.cleaned_data.get("note") or "",
                quantity=form.cleaned_data.get("quantity"),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Bring list line changed.")
        elif action == "remove":
            social.remove_bring_item(line, actor=request.user, request=request)
            messages.success(request, "Removed from the bring list.")
        else:
            raise Http404
    except social.SocialError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    return redirect("event_detail", pk=line.event_id)


@login_required
@require_POST
def event_want_add(request, pk):
    """A committee member asks for an item ("Chairs", 10)."""
    event = _event(request, pk)
    if not social.can_manage_event(request.user, event):
        raise Http404
    form = WantForm(request.POST)
    if not form.is_valid():
        messages.error(
            request,
            f"Name the item (up to {social.BRING_ITEM_MAX} characters) and how many are wanted "
            f"(1 to {social.WANT_QUANTITY_MAX}).",
        )
        return redirect(reverse("event_detail", args=[event.pk]) + "#bring")
    try:
        social.add_want(
            event,
            item=form.cleaned_data["item"],
            needed=form.cleaned_data["needed"],
            actor=request.user,
            request=request,
        )
    except social.SocialError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    else:
        messages.success(request, "Added to the list of items wanted.")
    return redirect(reverse("event_detail", args=[event.pk]) + "#bring")


@login_required
@require_POST
def event_want_action(request, pk, action):
    want = social.want_for_user(pk, request.user)
    if action not in ("change", "remove") or not social.can_manage_event(request.user, want.event):
        raise Http404
    back = reverse("event_detail", args=[want.event_id]) + "#bring"
    try:
        if action == "change":
            form = WantForm(request.POST)
            if not form.is_valid():
                messages.error(request, "Name the item and how many are wanted.")
                return redirect(back)
            social.change_want(
                want,
                item=form.cleaned_data["item"],
                needed=form.cleaned_data["needed"],
                actor=request.user,
                request=request,
            )
            messages.success(request, "Item changed.")
        else:
            social.remove_want(want, actor=request.user, request=request)
            messages.success(request, "Item taken off the list.")
    except social.SocialError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    return redirect(back)


@login_required
@require_POST
def event_want_signup(request, pk):
    """Sign up to bring some of a wanted item; a committee member may name a
    current owner who told them (shown as "added by")."""
    want = social.want_for_user(pk, request.user)
    event = want.event
    back = reverse("event_detail", args=[event.pk]) + "#bring"
    form = WantSignupForm(request.POST)
    if not form.is_valid():
        messages.error(request, f"How many: 1 to {social.WANT_QUANTITY_MAX}.")
        return redirect(back)
    person = None
    chosen = form.cleaned_data.get("person")
    if chosen:
        owners = social.owners_to_name(event, request.user)
        person = next((p for p in owners if p.pk == chosen), None)
        if person is None:
            raise Http404
    try:
        social.add_bring_item(
            event,
            want=want,
            quantity=form.cleaned_data["quantity"],
            note=form.cleaned_data.get("note") or "",
            person=person,
            actor=request.user,
            request=request,
        )
    except social.SocialError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    else:
        messages.success(request, "You are on the bring list. Thank you!")
    return redirect(back)


@login_required
@require_GET
def event_bring_pdf(request, pk):
    """ "Who's bringing what", printed (owner 2026-12-05, 0.77.0): for the
    committee running the event and the board. Out of scope is 404."""
    from audit.services import record_event
    from comms import event_pdf

    event = _event(request, pk)
    if event.hosted_by_id is None or not social.can_manage_event(request.user, event):
        raise Http404
    wants = social.wants_for(event, request.user)
    others = [r for r in social.bring_list(event, request.user) if r.line.want_id is None]
    data = event_pdf.bring_pdf(event, wants, others)
    record_event(
        "event.bring_printed",
        actor=request.user,
        request=request,
        target=event,
        metadata={"items": len(wants), "lines": sum(len(w.lines) for w in wants) + len(others)},
    )
    return event_pdf.response(data, f"event-{event.pk}-who-is-bringing-what.pdf")
