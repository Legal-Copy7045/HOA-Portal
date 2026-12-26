"""Scheduled jobs and restarts (D-JOB-TIMES): one page with every job and its time, the
restart window and what needs a restart. The board reads it; sysadmins change it."""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render

from core import (
    backup_schedule,
    dr_test,
    environment,
    host_tasks,
    job_times,
    policy,
    restart_window,
)

TIME = {"widget": forms.TimeInput(attrs={"type": "time"}, format="%H:%M")}


@login_required
def scheduled_jobs(request):
    policy.require(request.user, "system.view_tasks")
    saved = restart_window.row()
    return render(
        request,
        "core/scheduled_jobs.html",
        {
            "can_run": policy.can(request.user, "system.run_task"),
            "window": restart_window.current(),
            "saved": saved,
            "software_night": restart_window.DAY_NAMES[saved.software_day],
            "next_window": restart_window.next_start(),
            "need": restart_window.needed(),
            "waiting": restart_window.scheduled(),
            "running": restart_window.running_words(),
            "groups": job_times.groups(),
            "fixed": job_times.fixed(),
            "backup": backup_schedule.BackupSchedule.objects.filter(pk=1).first()
            or backup_schedule.BackupSchedule(),
            "backup_next": backup_schedule.next_run(),
            "backup_last": backup_schedule.last_backup_task(),
            "recovery_next": dr_test.next_slot() if dr_test.enabled() else None,
            "is_test": environment.is_test(),
            "agent_warning": not host_tasks.agent_ok(),
        },
    )


class JobTimeForm(forms.Form):
    run_at = forms.TimeField(label="Time of day", **TIME)


@login_required
def job_time(request, name: str):
    """One job's time of day."""
    policy.require(request.user, "system.run_task")
    row = job_times.rows().get(name)
    if row is None:
        raise Http404
    job, usual = job_times.JOBS[name], job_times.usual_time(name)
    form = JobTimeForm(request.POST or None, initial={"run_at": job_times.coming()[name]})
    if request.method == "POST":
        back = request.POST.get("do") == "usual"
        if back or form.is_valid():
            try:
                job_times.save(
                    request.user,
                    name,
                    usual if back else form.cleaned_data["run_at"],
                    request=request,
                )
            except job_times.TimeRefused as exc:
                form.is_valid()
                form.add_error(None, str(exc))
            else:
                messages.success(request, f"Saved. {row.title}: the new time counts from tomorrow.")
                return redirect("scheduled_jobs")
    form.fields["run_at"].help_text = (
        f"Between {job_times.clock(job.earliest)} and {job_times.clock(job.latest)}, "
        "in the community's time zone."
    )
    return render(
        request,
        "core/job_time.html",
        {
            "row": row,
            "job": job,
            "usual": job_times.clock(usual),
            "after": [job_times.rows()[n] for n in job.after],
            "window": restart_window.current(),
            "form": form,
        },
        status=400 if form.errors else 200,
    )


class WindowForm(forms.Form):
    start = forms.TimeField(label="From", **TIME)
    end = forms.TimeField(label="To", **TIME)
    software_day = forms.TypedChoiceField(
        label="Night for the server's own software",
        coerce=int,
        choices=list(enumerate(restart_window.DAY_NAMES)),
        help_text="Once a week the server updates its own software halfway through the window. "
        "The portal can be away for about a minute.",
    )
    when_needed = forms.BooleanField(
        label="Restart in the window by itself when a restart is needed",
        required=False,
        help_text="At most once a night, and only when nobody is using the portal. The system "
        "administrators get an email with the result.",
    )


@login_required
def restart_window_edit(request):
    policy.require(request.user, "system.run_task")
    saved = restart_window.row()
    form = WindowForm(
        request.POST or None,
        initial={
            "start": saved.start_at,
            "end": saved.end_at,
            "software_day": saved.software_day,
            "when_needed": saved.when_needed,
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            restart_window.save(request.user, **form.cleaned_data, request=request)
        except restart_window.WindowRefused as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Restart window saved.")
            return redirect("scheduled_jobs")
    return render(
        request,
        "core/restart_window.html",
        {"form": form, "saved": saved},
        status=400 if form.errors else 200,
    )
