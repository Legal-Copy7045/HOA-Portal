"""Admin -> Server tasks (decision D36): start an allowlisted host task and
see the history. Sysadmins start tasks; the board sees the history.
Settings -> Demo data (D53): a sysadmin reseeds a demo or test portal.
System status -> Restart the portal (D91): a sysadmin restarts web and worker.
Backups -> Restore from a backup (D98): a sysadmin restores one backup point."""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from community import demo
from core import (
    auto_install,
    backup_points,
    demo_reseed,
    environment,
    fresh_mfa,
    host_tasks,
    offsite,
    policy,
    release_preview,
    restart_window,
)
from core.models import HostTask

HISTORY_ROWS = 50


@login_required
def server_tasks(request):
    policy.require(request.user, "system.view_tasks")
    if request.method == "POST":
        policy.require(request.user, "system.run_task")
        kind = request.POST.get("kind", "")
        if kind == HostTask.Kind.RESEED_DEMO and demo_reseed.allowed():
            # Needs a dataset and the typed word: started from Demo data only.
            return redirect("demo_data")
        if kind == HostTask.Kind.RESTART_APP:
            # Needs its confirmation step and a fresh sign-in check (D91).
            return redirect("system_restart")
        if kind in (HostTask.Kind.SEND_TEST_COPY, HostTask.Kind.REFRESH_TEST_COPY):
            # The test box (D132): its own page, approvals and a fresh second factor.
            return redirect("test_copy")
        if kind == HostTask.Kind.RESTORE_BACKUP:
            # Needs a backup point, the typed word and a fresh second factor (D98).
            return redirect("backup_restore")
        from core import browser_ops

        if kind in browser_ops.GUARDED:
            # Its own page: confirmation, fresh second factor, approval (D136).
            page = browser_ops.page_for(kind)
            return redirect(page, kind=kind) if page == "server_secret" else redirect(page)
        try:
            host_tasks.request_task(request.user, kind, request=request)
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            label = host_tasks.BY_KIND[kind].label
            messages.success(
                request,
                f"{label}: requested. The server starts it within a minute; "
                "this page shows the result when it is done.",
            )
        # Only the one known page: never a URL taken from the form.
        if request.POST.get("next") == "system_status":
            return redirect("system_status")
        return redirect("server_tasks")
    # D-SYSADMIN (owner 2026-12-18): the tasks live on System administration's
    # area pages; the board, which reads them without health figures (D9),
    # lands on Task history.
    from core import sysadmin

    return redirect(sysadmin.home_url(request.user))


def tasks_context(request) -> dict:
    """What Server tasks showed: the backups and update cards, the task list
    and the history, for System administration's pages."""
    can_run = policy.can(request.user, "system.run_task")
    from core import browser_ops

    browser_ops.expire_stale()
    rows = HostTask.objects.select_related("requested_by")[:HISTORY_ROWS]
    history = [HistoryRow(t) for t in rows]
    status = host_tasks.current()
    agent_warning = not host_tasks.agent_ok() and not (
        status and status.state == HostTask.State.RUNNING
    )
    backups = host_tasks.backups_overview()
    dr = _dr_overview()
    tasks = host_tasks.offered()
    return {
        "tasks": tasks,
        "task_groups": task_groups(tasks),
        "do_first": _do_first(backups, dr),
        "can_run": can_run,
        "current": HistoryRow(status) if status else None,
        "history": history,
        # While a long task runs the agent is busy, not missing.
        "agent_warning": agent_warning,
        "agent_seen": host_tasks.agent_seen(),
        "backups": backups,
        "schedule": _schedule_summary(),
        "dr": dr,
        "update": _update_summary(),
        # D198: a preview running or on offer (never on the production stage).
        "release_preview": release_preview.summary(request.user),
        "auto_install": auto_install.summary(request.user),
        "guarded": [
            {"spec": g, "page": browser_ops.page_for(g.kind)}
            for g in browser_ops.GUARDED.values()
            # The test box's two tasks (D132) only where they apply.
            if not (g.production_only and environment.is_test())
            and not (g.test_only and not environment.is_test())
        ],
        "waiting": [HistoryRow(t) for t in browser_ops.pending()],
        "environment": environment.summary(),
        "paused_jobs": environment.PEOPLE_FACING_JOBS if environment.is_test() else (),
        # D163: the Testers list, on test systems only.
        "testers": _testers_summary(),
    }


# WD-BOARD-027 (0.68.0): the task list in groups, presentation only (who may
# start a task is unchanged). A kind not named here goes under "Other".
TASK_GROUPS = (
    (
        "Backups and recovery",
        (
            "backup",
            "prune_backups",
            "restore_drill",
            "restore_drill_offsite",
            "offsite_lock_check",
            "restore_backup",
            "dr_test",
            "recovery_kit",
            "restore_kit",
        ),
    ),
    (
        "Keys, passwords and the tunnel",
        (
            "rotate_secret_key",
            "rotate_db_password",
            "rotate_kek",
            "restore_secret_key",
            "replace_tunnel_token",
            "tunnel_orphans",
        ),
    ),
    ("Where files are kept", ("files_to_r2", "files_to_local", "files_remove_local")),
    (
        "Updates, restarts and repairs",
        (
            "install_preview",
            "harden_host",
            "livepatch_on",
            "livepatch_off",
            "restart_app",
            "reboot_server",
            "repair_agent",
            "repair_health_timer",
            "free_disk",
        ),
    ),
    ("Checks and tests", ("health_check", "test_alert", "update_log", "restart_record_chain")),
    ("Demo data and the test box", ("reseed_demo", "send_test_copy", "refresh_test_copy")),
)


def task_groups(tasks) -> list[dict]:
    """The offered tasks in TASK_GROUPS order; empty groups left out."""
    by_kind = {str(t.kind): t for t in tasks}
    out, placed = [], set()
    for title, kinds in TASK_GROUPS:
        rows = [by_kind[k] for k in kinds if k in by_kind]
        placed.update(k for k in kinds if k in by_kind)
        if rows or title == "Checks and tests":  # the test email always sits there
            out.append({"title": title, "tasks": rows, "checks": title == "Checks and tests"})
    rest = [t for k, t in by_kind.items() if k not in placed]
    if rest:
        out.append({"title": "Other", "tasks": rest, "checks": False})
    return out


def _do_first(backups, dr) -> list[dict]:
    """ "Do these first" on Server tasks, under the notice shown while the
    server's agent is silent (that one is the first thing to do and is not
    repeated): what leaves the association without a working backup."""
    out = []
    if backups and not backups.get("ok"):
        out.append(
            {
                "label": "Backups need attention",
                "detail": backups.get("detail", ""),
                "url": "#backups",
                "link": "See Backups",
            }
        )
    last = (dr or {}).get("last")
    if dr and dr.get("enabled") and (last is None or last.outcome != "passed"):
        out.append(
            {
                "label": "Disaster recovery test",
                "detail": "None has passed yet." if last is None else "The last test did not pass.",
                "url": reverse("dr_test"),
                "link": "Open the test",
            }
        )
    return out


def _testers_summary() -> dict | None:
    from comms import testmail

    summary = testmail.summary()
    return summary if summary["active"] else None


def _schedule_summary() -> dict:
    from core import backup_schedule

    s = backup_schedule.BackupSchedule.get()
    return {
        "mode": s.mode,
        "run_at": s.run_at,
        "clock": backup_schedule.clock_words(s.run_at),
        "next": backup_schedule.next_run(),
        "last": backup_schedule.last_backup_task(),
        "last_prune": backup_schedule.last_prune_task(),
        "local": backup_schedule.counts("local", s),
        "offsite": backup_schedule.counts("offsite", s),
    }


class ScheduleForm(forms.Form):
    mode = forms.ChoiceField(
        label="Scheduled backup",
        choices=[("daily", "Every day"), ("off", "Off (only when started by hand)")],
    )
    run_at = forms.TimeField(
        label="Time of day",
        widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        help_text="In the community's time zone. The backup starts within a few minutes of it.",
    )

    def __init__(self, *args, clock: dict | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if clock:
            # The saved time in the community's zone and on the server's own
            # clock (UTC), so nobody has to work out the difference (owner, 0.52.0).
            # The field template marks help text safe: escape what is not ours.
            self.fields["run_at"].help_text = escape(
                f"In the community's time zone ({clock['zone']}): {clock['line']} "
                "The backup starts within a few minutes of it."
            )

    # The floors (core.backup_schedule.FLOOR): 7 daily, 4 weekly, 3 monthly.
    local_daily = forms.IntegerField(label="Daily", min_value=7, max_value=400)
    local_weekly = forms.IntegerField(label="Weekly", min_value=4, max_value=400)
    local_monthly = forms.IntegerField(label="Monthly", min_value=3, max_value=400)
    offsite_daily = forms.IntegerField(label="Daily", min_value=7, max_value=400)
    offsite_weekly = forms.IntegerField(label="Weekly", min_value=4, max_value=400)
    offsite_monthly = forms.IntegerField(label="Monthly", min_value=3, max_value=400)


@login_required
def backup_schedule(request):
    """Server tasks -> Backup schedule (D118): when the backup runs and how many
    daily, weekly and monthly backups to keep, on the server and off-site; what
    the counts would keep now, the next run and the last results. The board sees
    it; sysadmins change it."""
    from core import backup_schedule as schedule

    policy.require(request.user, "system.view_tasks")
    can_run = policy.can(request.user, "system.run_task")
    current = schedule.BackupSchedule.get()
    initial = {
        "mode": current.mode,
        "run_at": current.run_at,
        **{
            f: getattr(current, f)
            for f in (
                "local_daily",
                "local_weekly",
                "local_monthly",
                "offsite_daily",
                "offsite_weekly",
                "offsite_monthly",
            )
        },
    }
    clock = schedule.clock_words(current.run_at)
    form = ScheduleForm(request.POST or None, initial=initial, clock=clock)
    if request.method == "POST":
        policy.require(request.user, "system.run_task")
        if form.is_valid():
            d = form.cleaned_data
            try:
                saved = schedule.save(
                    mode=d["mode"],
                    run_at=d["run_at"],
                    local=(d["local_daily"], d["local_weekly"], d["local_monthly"]),
                    offsite=(d["offsite_daily"], d["offsite_weekly"], d["offsite_monthly"]),
                    actor=request.user,
                    request=request,
                )
            except schedule.ScheduleError as exc:
                form.add_error(None, str(exc))
            else:
                if saved.lowering is not None:
                    messages.success(
                        request,
                        "Backup schedule saved. Keeping fewer backups than the defaults needs a "
                        "board member to agree; it then takes effect after a 48-hour notice. "
                        "Until then the current counts stay.",
                    )
                else:
                    messages.success(request, "Backup schedule saved.")
                return redirect("backup_schedule")
    return render(
        request,
        "core/backup_schedule.html",
        {
            "form": form,
            "can_run": can_run,
            "summary": _schedule_summary(),
            "keeps": schedule.will_keep(),
            "offsite_configured": offsite.configured(),
            "agent_warning": not host_tasks.agent_ok(),
        },
        status=400 if request.method == "POST" and form.errors else 200,
    )


class HistoryRow:
    """A task as shown: agent-written text cleaned again before display."""

    def __init__(self, task: HostTask):
        self.task = task
        spec = host_tasks.BY_KIND.get(task.kind)
        self.label = spec.label if spec else "Unknown task"
        if task.kind == HostTask.Kind.RESEED_DEMO and task.dataset in demo.BY_NAME:
            self.label = f"{self.label} ({demo.BY_NAME[task.dataset].label})"
        if task.kind == HostTask.Kind.RESTORE_BACKUP and task.backup:
            self.label = f"{self.label} ({backup_points.label(task.backup)})"
        self.summary = host_tasks.clean(task.summary, 500)
        self.tail = host_tasks.clean(task.output_tail, 8400)
        # Show the last update log (0.80.0): the text is on its own page.
        self.own_page = ""
        if task.kind == HostTask.Kind.UPDATE_LOG:
            self.tail = ""
            self.own_page = "server_update_log"


def _dr_overview():
    from core import dr_test

    try:
        return dr_test.overview()
    except Exception:  # a status read never breaks the page
        return None


def release_is_older(latest: str, running: str) -> bool:
    """True when release ``latest`` (MAJOR.MINOR.PATCH) is older than the
    ``running`` one; False when either is not such a number."""

    def parse(v: str):
        parts = (v or "").strip().split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            return None
        return tuple(int(p) for p in parts)

    a, b = parse(latest), parse(running)
    return bool(a and b and a < b)


# The check is out of date after a day, or while the agent is not answering.
UPDATE_CHECK_STALE = datetime.timedelta(days=1)


def _update_summary(now=None):
    """The Portal update card (0.72.1): what runs, the newest release, how
    fresh the check is, the last update and one pill. The agent and status
    logic is System status's own (``core.views._update_status``)."""
    from django.conf import settings
    from django.utils.timesince import timesince

    from core import code_key
    from core.views import _update_status

    now = now or timezone.now()
    info = _update_status()
    if info is None:
        return None
    s = info["s"]
    agent_ok = info["agent_ok"]
    running = settings.APP_RELEASE
    checked = s.checked_at
    stale = not checked or checked < now - UPDATE_CHECK_STALE
    check_error = (getattr(s, "check_error", "") or "").strip()
    out_of_date = stale or not agent_ok or bool(check_error)
    latest = (s.latest_version or "").strip()
    plural = "s" if s.behind != 1 else ""
    # 0.91.2 (D206, review BUG-002): a server on a branch ahead of the newest
    # release is offered the release to go back to, not as an update.
    older = bool(s.behind) and release_is_older(latest, running)
    if older:
        newest = f"Version {latest} (older than the one running)"
    elif latest and latest != running:
        newest = f"Version {latest}"
    elif s.behind and latest:
        newest = f"Same release, {s.behind} newer change{plural}"
    elif s.behind:
        newest = f"{s.behind} newer change{plural}"
    elif not checked:
        newest = "Not known yet"
    else:
        newest = "Same as running"
    if not checked:
        checked_text = "Never"
    else:
        ago = timesince(checked, now).split(",")[0].replace("\xa0", " ")
        checked_text = "just now" if ago.startswith("0 ") else f"{ago} ago"
    failed_unrecorded = s.state == "failed" and "did not record its result" in s.message
    when = s.state_changed_at
    stamp = timezone.localtime(when).strftime("%b %-d, %-I:%M %p") if when else ""
    if s.state == "succeeded":
        last = f"Succeeded{f', {stamp}' if stamp else ''}"
    elif s.state == "failed":
        msg = s.message.strip()
        if msg and not msg.endswith("."):
            msg += "."
        last = msg if failed_unrecorded else f"Failed{f', {stamp}' if stamp else ''}. {msg}".strip()
    elif s.state == "scheduled" and s.scheduled_for:
        sf = timezone.localtime(s.scheduled_for)
        last = f"Scheduled for {sf.strftime('%b %-d, %-I:%M %p')}"
    elif s.state == "requested":
        last = "Requested; starting within a minute"
    elif s.state == "running":
        last = f"Running now{f', since {stamp}' if stamp else ''}"
    else:
        last = "None recorded yet"
    # D-AUTOINSTALL: the agent asked for it on a test system, not a person.
    if getattr(s, "auto_requested", False) and s.state in (
        "succeeded",
        "failed",
        "requested",
        "running",
    ):
        last = f"{last.rstrip('.')} (automatic install, test system)."
    if s.state == "failed":
        tone, pill = ("warning" if failed_unrecorded else "danger"), "Needs attention"
    elif out_of_date:
        tone, pill = "warning", "Needs attention"
    elif older:
        tone, pill = "warning", "Newer than the release"
    elif s.behind or s.state in ("requested", "running", "scheduled"):
        tone, pill = "warning", "Update available"
    else:
        tone, pill = "success", "OK"
    if s.state == "failed":
        detail = "The last update did not finish."
    elif not agent_ok:
        detail = "The server's update agent is not answering, so this check is out of date."
    elif check_error:
        detail = f"The last check did not work: {check_error}"
    elif stale:
        detail = "The last check is out of date."
    elif older:
        detail = (
            f"This server runs {running}, newer than the newest release. Installing goes back to "
            f"{latest}; database changes made by the newer version stay, so take a backup first."
        )
    elif s.behind and latest and latest != running:
        detail = f"Version {latest} is available."
    elif s.behind:
        detail = f"An update is available: {s.behind} newer change{plural}."
    elif s.state in ("requested", "running", "scheduled"):
        detail = "An update is on its way."
    else:
        detail = "Up to date."
    return {
        "running": running,
        "build": settings.APP_VERSION,
        "newest": newest,
        "checked": checked_text,
        "out_of_date": out_of_date,
        "check_error": check_error,
        "code_key": code_key.row(s),
        "older": older,
        "agent_ok": agent_ok,
        "last": last,
        "tone": tone,
        "pill": pill,
        "detail": detail,
        "behind": bool(s.behind),
        "busy": s.state in ("requested", "running"),
        "scheduled": s.state == "scheduled",
        "nightly": restart_window.start_label(),
    }


@login_required
def server_update_log(request):
    """Server tasks -> Show the last update log (0.80.0): the latest update
    run from the server's update log, as the agent fetched and cleaned it.
    Who reads it follows Server tasks' history (board and sysadmins,
    ``system.view_tasks``); asking the server for it is a server task
    (sysadmins, ``system.run_task``), audited by its kind like every task,
    never with the log's text. The text is cleared after
    ``host_tasks.UPDATE_LOG_KEEP``."""
    policy.require(request.user, "system.view_tasks")
    if request.method == "POST":
        policy.require(request.user, "system.run_task")
        try:
            host_tasks.request_task(request.user, HostTask.Kind.UPDATE_LOG, request=request)
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Asked the server for the update log. It answers within a minute; "
                "refresh this page to see it.",
            )
        return redirect("server_update_log")
    status = host_tasks.current()
    last = host_tasks.last_update_log()
    expired = bool(
        last and last.state == HostTask.State.SUCCEEDED and host_tasks.update_log_expired(last)
    )
    return render(
        request,
        "core/server_update_log.html",
        {
            "can_run": policy.can(request.user, "system.run_task"),
            "current": HistoryRow(status) if status else None,
            "last": HistoryRow(last) if last else None,
            "log": host_tasks.update_log_text(last),
            "expired": expired,
            "keep_days": host_tasks.UPDATE_LOG_KEEP_DAYS,
            "agent_warning": not host_tasks.agent_ok()
            and not (status and status.state == HostTask.State.RUNNING),
        },
    )


@login_required
def system_restart(request):
    """System status -> Restart the portal (D91): sysadmins only (others 403
    before anything else), then this confirmation page (no re-check,
    D168). POST asks the server agent for the fixed restart_app
    task; the agent restarts web and worker with both compose files."""
    policy.require(request.user, "system.run_task")
    return _system_restart(request)


def _system_restart(request):
    from core import busy

    if request.method == "POST":
        when = request.POST.get("when", "now")
        if when not in ("now", "window"):
            raise Http404
        run_after = restart_window.next_start() if when == "window" else None
        try:
            if request.POST.get("action") == "cancel":
                host_tasks.cancel_restart(request.user, request=request)
                messages.success(request, "The restart set for the window was canceled.")
                return redirect("system_restart")
            if when == "now" and (why := busy.refusal(request, "The portal was not restarted")):
                raise host_tasks.HostTaskRefused(why)
            task = host_tasks.request_task(
                request.user,
                HostTask.Kind.RESTART_APP,
                request=request,
                confirmation=request.POST.get("confirm", ""),
                run_after=run_after,
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"Restart set for {timezone.localtime(task.run_after):%b %-d at %-I:%M %p}."
                if task.run_after
                else "Restart requested. The server starts it within a minute; the portal is "
                "unavailable for up to a minute, then this page shows the result.",
            )
        return redirect("system_restart")
    status = host_tasks.current()
    last = host_tasks.last_restart()
    wait = host_tasks.restart_wait()
    return render(
        request,
        "core/system_restart.html",
        {
            "busy_now": busy.current(request),
            "scheduled": host_tasks.scheduled_restart(),
            "next_window": restart_window.next_start(),
            "running": restart_window.running_words(),
            "confirm_text": host_tasks.RESTART_CONFIRM_TEXT,
            "confirm_value": host_tasks.RESTART_CONFIRM_VALUE,
            "current": HistoryRow(status) if status else None,
            "last": HistoryRow(last) if last else None,
            "wait_minutes": max(1, -(-int(wait.total_seconds()) // 60)) if wait else 0,
            "agent_warning": not host_tasks.agent_ok()
            and not (status and status.state == HostTask.State.RUNNING),
        },
    )


class ReseedForm(forms.Form):
    dataset = forms.ChoiceField(label="Dataset", choices=[(d.name, d.label) for d in demo.DATASETS])
    attach_requester = forms.BooleanField(
        label=(
            "After reseeding, make me a board member and the owner of a demo home in the new data"
        ),
        required=False,
        initial=True,
    )
    confirm = forms.CharField(
        label=f"Type {host_tasks.RESEED_WORD} to confirm",
        max_length=20,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )

    def clean_confirm(self):
        value = self.cleaned_data["confirm"].strip()
        if value != host_tasks.RESEED_WORD:
            raise forms.ValidationError(f"Type {host_tasks.RESEED_WORD} in capitals.")
        return value


@login_required
def demo_data(request):
    """Settings -> Demo data: only where demo data is allowed (404 elsewhere),
    sysadmins only. Asks the server agent to reseed; never does it here."""
    if not demo_reseed.allowed():
        raise Http404
    policy.require(request.user, "system.run_task")
    form = ReseedForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            host_tasks.request_task(
                request.user,
                HostTask.Kind.RESEED_DEMO,
                request=request,
                dataset=form.cleaned_data["dataset"],
                confirmation=form.cleaned_data["confirm"],
                attach_requester=form.cleaned_data["attach_requester"],
            )
        except host_tasks.HostTaskRefused as exc:
            form.add_error(None, str(exc))
        else:
            label = demo.get(form.cleaned_data["dataset"]).label
            messages.success(
                request,
                f"Reseed with “{label}”: requested. The server starts within a minute and "
                "it takes about 10\u201320 minutes; the portal is unavailable meanwhile. Then sign "
                "in again.",
            )
            return redirect("demo_data")
    status = host_tasks.current()
    return render(
        request,
        "core/demo_data.html",
        {
            "form": form,
            "datasets": demo.DATASETS,
            "last_seed": demo_reseed.last_seed(),
            "labels": {d.name: d.label for d in demo.DATASETS},
            "reseeds": [HistoryRow(t) for t in demo_reseed.recent_reseeds()],
            "current": HistoryRow(status) if status else None,
            "confirm_text": host_tasks.RESEED_CONFIRM_TEXT,
            "reseed_reset": host_tasks.RESEED_RESET.removeprefix("Replaced by fictional data: "),
            "reseed_kept": host_tasks.RESEED_KEPT.removeprefix("Kept: "),
            "reseed_time": host_tasks.RESEED_TIME,
            "word": host_tasks.RESEED_WORD,
            "agent_warning": not host_tasks.agent_ok()
            and not (status and status.state == HostTask.State.RUNNING),
        },
    )


class RestoreForm(forms.Form):
    backup = forms.ChoiceField(label="Backup point", widget=forms.RadioSelect)
    confirm = forms.CharField(
        label=f"Type {host_tasks.RESTORE_WORD} to confirm",
        max_length=20,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )

    def __init__(self, *args, points=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["backup"].choices = [(p.ident, p.ident) for p in points if not p.refusal]

    def clean_confirm(self):
        value = self.cleaned_data["confirm"]
        if value != host_tasks.RESTORE_WORD:
            raise forms.ValidationError(f"Type {host_tasks.RESTORE_WORD} exactly, in capitals.")
        return value


@login_required
def backup_restore(request):
    """Backups -> Restore from a backup (D98): sysadmins only (others 403
    before anything else), then a fresh passkey or authenticator check
    (never a password or an emailed code), then this page: the backup points
    the server listed, what happens, the typed word. POST asks the server
    agent for the fixed restore_backup task with the chosen point's name."""
    policy.require(request.user, "system.run_task")
    return _backup_restore(request)


@fresh_mfa.required
def _backup_restore(request):
    from core import restored
    from payments import restore_catchup

    if request.method == "POST" and request.POST.get("action") == "resume_jobs":
        # After a restore (core/restored.py): the jobs that charge or chase people.
        if restored.pending_now() is None:
            messages.info(request, "The automatic jobs were already running again.")
            return redirect("backup_restore")
        found = restore_catchup.resume_by_person(request.user, request)
        left = found.missing
        messages.success(
            request,
            "Automatic jobs are running again. The board was emailed."
            + (
                f" {left} online payment(s) made since the backup are still not recorded, so those "
                "homes may be charged again or get a statement without them."
                if left
                else ""
            )
            + (
                " The payment service could not be asked which payments were made since the "
                "backup, so check its own list."
                if left is None
                else ""
            )
            + (restore_catchup.RECORDING_WORDS if found.recording else ""),
        )
        return redirect("backup_restore")
    inv = backup_points.inventory()
    points = inv["local"] + inv["offsite"]
    form = RestoreForm(request.POST or None, points=points)
    if request.method == "POST" and form.is_valid():
        try:
            host_tasks.request_task(
                request.user,
                HostTask.Kind.RESTORE_BACKUP,
                request=request,
                backup=form.cleaned_data["backup"],
                confirmation=form.cleaned_data["confirm"],
            )
        except host_tasks.HostTaskRefused as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Restore requested. The board and the sysadmins were emailed. The server "
                "starts within a minute with a safety backup; the portal is then unavailable "
                "for several minutes. Sign in again afterwards.",
            )
            return redirect("backup_restore")
    status = host_tasks.current()
    last = host_tasks.last_restore()
    return render(
        request,
        "core/backup_restore.html",
        {
            "form": form,
            "inv": inv,
            "selected": form["backup"].value() if form.is_bound else "",
            "restored": restore_catchup.status(),
            "keys_changed_at": backup_points.keys_changed_at(),
            "keys_lost_words": backup_points.KEYS_LOST_WORDS,
            "installed": backup_points.installed_release(),
            "word": host_tasks.RESTORE_WORD,
            "confirm_text": host_tasks.RESTORE_CONFIRM_TEXT,
            "current": HistoryRow(status) if status else None,
            "last": HistoryRow(last) if last else None,
            "has_passkey": fresh_mfa.has_passkey(request.user),
            "window_minutes": fresh_mfa.window_seconds(request) // 60,
            "agent_warning": not host_tasks.agent_ok()
            and not (status and status.state == HostTask.State.RUNNING),
        },
    )
