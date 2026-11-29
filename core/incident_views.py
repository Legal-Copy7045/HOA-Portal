"""Incidents (D108): the list with Declare an incident, and one incident's
page with its timeline, Add to the timeline and Close with the review.
Board, sysadmins (``incident.manage``) and the auditor (read only)."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from core import incidents, policy
from core.models import (
    BreachAssessment,
    IncidentEntryKind,
    IncidentKind,
    IncidentSeverity,
)

NO_PERSONAL = "Operations words only: no names, addresses, account numbers or keys."


class DeclareForm(forms.Form):
    title = forms.CharField(max_length=120, help_text="A few words, e.g. Outgoing email down.")
    kind = forms.ChoiceField(choices=IncidentKind.choices)
    severity = forms.ChoiceField(choices=IncidentSeverity.choices)
    summary = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 4}),
        max_length=2000,
        label="What was noticed",
        help_text=NO_PERSONAL,
    )


class EntryForm(forms.Form):
    kind = forms.ChoiceField(choices=IncidentEntryKind.choices, label="Entry")
    severity = forms.ChoiceField(
        choices=[("", "(unchanged)"), *IncidentSeverity.choices],
        required=False,
        help_text="Only for a severity change.",
    )
    text = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}), max_length=2000, help_text=NO_PERSONAL
    )


class CloseForm(forms.Form):
    breach_assessment = forms.ChoiceField(
        choices=BreachAssessment.choices,
        help_text="Section 7 of the procedure: ask counsel before deciding a breach is not "
        "notifiable under 73 P.S. § 2301 et seq.",
    )
    cause = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), max_length=2000)
    review = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 5}),
        max_length=4000,
        label="Post-incident review",
        help_text="What happened, what worked, what did not.",
    )
    follow_ups = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        max_length=2000,
        required=False,
        label="Follow-ups",
    )


@login_required
def incident_list(request):
    policy.require(request.user, incidents.VIEW)
    can_manage = policy.can(request.user, incidents.MANAGE)
    form = DeclareForm(request.POST or None)
    if request.method == "POST":
        policy.require(request.user, incidents.MANAGE)
        if form.is_valid():
            try:
                incident = incidents.declare(
                    **form.cleaned_data, actor=request.user, request=request
                )
            except incidents.IncidentError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request, "Incident declared; the board and the sysadmins have been emailed."
                )
                return redirect("incident_detail", incident.pk)
    rows = [
        (i, IncidentSeverity(incidents.current_severity(i)).label, not incidents.is_open(i))
        for i in incidents.visible(request.user)
    ]
    return render(
        request,
        "core/incidents.html",
        {"rows": rows, "form": form, "can_manage": can_manage},
    )


@login_required
def incident_detail(request, pk):
    policy.require(request.user, incidents.VIEW)
    incident = get_object_or_404(incidents.visible(request.user), pk=pk)
    can_manage = policy.can(request.user, incidents.MANAGE)
    entry_form = EntryForm(request.POST if request.POST.get("step") == "entry" else None)
    close_form = CloseForm(request.POST if request.POST.get("step") == "close" else None)
    if request.method == "POST":
        policy.require(request.user, incidents.MANAGE)
        step = request.POST.get("step")
        form = entry_form if step == "entry" else close_form if step == "close" else None
        if form is not None and form.is_valid():
            try:
                if step == "entry":
                    incidents.add_entry(
                        incident, **form.cleaned_data, actor=request.user, request=request
                    )
                    messages.success(request, "Added to the timeline.")
                else:
                    incidents.close(
                        incident, **form.cleaned_data, actor=request.user, request=request
                    )
                    messages.success(request, "Incident closed with its review.")
            except incidents.IncidentError as exc:
                form.add_error(None, str(exc))
            else:
                return redirect("incident_detail", incident.pk)
    closure = getattr(incident, "closure", None) if not incidents.is_open(incident) else None
    return render(
        request,
        "core/incident_detail.html",
        {
            "incident": incident,
            "severity": IncidentSeverity(incidents.current_severity(incident)).label,
            "entries": list(incident.entries.select_related("author")),
            "closure": closure,
            "can_manage": can_manage,
            "entry_form": entry_form,
            "close_form": close_form,
        },
    )
