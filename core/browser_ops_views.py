"""Server set-up from the browser (D136): the pages of core.browser_ops.

Every page checks, in this order: signed in, the role (403 before anything
else), then a fresh passkey or authenticator check where the step needs one.
No page ever shows, stores or logs a server secret: typed secrets are sealed
for the agent at once (core.agent_seal) and never rendered back."""

from __future__ import annotations

from dataclasses import replace

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core import agent_seal, browser_ops, file_store, fresh_mfa, host_tasks, offsite, policy
from core import recovery_kit as kits
from core.models import HostTask, HostTaskDecision
from core.server_task_views import HistoryRow

Kind = HostTask.Kind


def _rows(kind, limit=5):
    return [HistoryRow(t) for t in HostTask.objects.filter(kind=kind)[:limit]]


def _agent_warning(status=None):
    status = status or host_tasks.current()
    return not host_tasks.agent_ok() and not (status and status.state == HostTask.State.RUNNING)


# --- One guarded task: confirm and ask ------------------------------------------------


@login_required
def server_secret(request, kind):
    """Server tasks -> one of the server's own secrets (or the extra tunnel
    connectors): what it does, the typed word, then the request."""
    policy.require(request.user, "system.run_task")
    spec = browser_ops.GUARDED.get(kind)
    if spec is None or browser_ops.page_for(kind) != "server_secret":
        raise Http404
    return _server_secret(request, spec)


def _server_secret(request, spec):
    # D168: the server's secrets ask for a fresh check from opening the
    # page through the request; the extra tunnel connectors do not.
    if spec.fresh and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request)
    if request.method == "POST":
        try:
            task = browser_ops.request(
                request.user,
                spec.kind,
                request=request,
                confirmation=request.POST.get("confirm", "").strip(),
                reason=request.POST.get("reason", "") if spec.reason else "",
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _requested_words(task, spec))
            return redirect("host_task_detail", pk=task.pk)
        return redirect("server_secret", kind=spec.kind)
    from core import record_chain

    expected = record_chain.overview()["expected"] if spec.reason else []
    return render(
        request,
        "core/server_secret.html",
        {
            "spec": spec,
            "waiting": [HistoryRow(t) for t in browser_ops.pending(spec.kind)],
            "history": _rows(spec.kind),
            "alone": spec.approval and browser_ops.approves_alone(request.user, request),
            "setup_mode": browser_ops.setup_mode(),
            "agent_warning": _agent_warning(),
            "orphans": browser_ops.server_channels()["orphans"],
            "expected": expected,
        },
    )


def _requested_words(task, spec) -> str:
    if task.state == HostTask.State.APPROVAL:
        return (
            f"{spec.label}: waiting for another board member's approval (within "
            f"{browser_ops.APPROVAL_HOURS} hours). The board was told."
        )
    if task.state == HostTask.State.INPUT:
        return f"{spec.label}: now enter the value below, once."
    if task.state == HostTask.State.SEALING:
        return (
            f"{spec.label}: requested. The background worker hands the saved token to the "
            "server first; the server starts it within a minute or two."
        )
    return f"{spec.label}: requested. The server starts it within a minute."


# --- One request: decide, enter the value, see the result ----------------------------


class InputForm(forms.Form):
    value = forms.CharField(
        label="Value",
        required=False,
        max_length=2000,
        strip=True,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
    )


@sensitive_post_parameters()
@login_required
def host_task_detail(request, pk):
    """A guarded request: its state, decisions and result. Board members
    approve or refuse (never their own); the requester cancels, or enters
    the one-time value once approved."""
    if not (
        policy.can(request.user, "system.view_tasks")
        or policy.can(request.user, "system.approve_keys")
    ):
        raise PermissionDenied("system.view_tasks")
    task = get_object_or_404(HostTask, pk=pk)
    spec = browser_ops.GUARDED.get(task.kind)
    if spec is None:
        raise Http404
    if request.method == "POST":
        # Kept while the person confirms it's them: a decision, never the value.
        request.fresh_secret_fields = ["value"]
        return _decide_or_input(request, task, spec)
    browser_ops.expire_stale()
    task.refresh_from_db()
    own = task.requested_by_id == request.user.pk
    return render(
        request,
        "core/host_task_detail.html",
        {
            "row": HistoryRow(task),
            "task": task,
            "spec": spec,
            "decisions": HostTaskDecision.objects.filter(task=task).select_related("by"),
            "can_decide": browser_ops.can_decide(request.user, task),
            "can_cancel": own and task.state in browser_ops.OPEN_STATES,
            "needs_input": own and task.state == HostTask.State.INPUT,
            "form": InputForm(),
            "fresh": fresh_mfa.is_fresh(request),
            "reveal_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "has_passkey": fresh_mfa.has_passkey(request.user),
            "seal_ready": agent_seal.available(),
            # EXP-002: what a kit restore would replace, for the approver.
            "replaces": kits.replacement_rows(task) if task.kind == Kind.RESTORE_KIT else [],
            "restore_problem": kits.restore_problem() if task.kind == Kind.RESTORE_KIT else "",
            "kit_no_ids": kits.no_ids_warning(task) if task.kind == Kind.RESTORE_KIT else "",
        },
    )


@sensitive_variables("value")
def _decide_or_input(request, task, spec):
    action = request.POST.get("action", "")
    # D168: only a task that needs it (secrets, the recovery kit, removing
    # files, Ubuntu Pro) asks again; cancelling never does.
    if action != "cancel" and spec.fresh and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request)
    try:
        if action in ("approve", "reject", "cancel"):
            browser_ops.decide(request.user, task, action, request=request)
            messages.success(request, "Recorded. The board was told.")
        elif action == "input":
            form = InputForm(request.POST)
            value = form.cleaned_data["value"] if form.is_valid() else ""
            if spec.input == "token" and not value:
                raise host_tasks.HostTaskRefused("Paste the new tunnel token first.")
            browser_ops.submit_input(request.user, task, value, request=request)
            messages.success(
                request,
                "Handed to the server, sealed. It starts within a minute; nothing typed was kept.",
            )
        else:
            raise Http404
    except host_tasks.HostTaskRefused as exc:
        messages.error(request, str(exc))
    return redirect("host_task_detail", pk=task.pk)


# --- Recovery kit ---------------------------------------------------------------------


class KitForm(forms.Form):
    passphrase = forms.CharField(
        label="Passphrase for the kit",
        max_length=300,
        strip=False,
        help_text="At least 16 characters or 5 words. Store it in the password manager apart "
        "from the kit. It is never stored or shown; without it the kit cannot be opened.",
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
    )
    again = forms.CharField(
        label="The passphrase again",
        max_length=300,
        strip=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
    )


def _kit_next(request) -> str:
    # Only the one known page: never a URL taken from the form.
    if request.POST.get("next") == "setup" or request.GET.get("next") == "setup":
        return reverse("setup_step", args=["review"])
    return reverse("recovery_kit")


@sensitive_post_parameters()
@login_required
def recovery_kit(request):
    """Server tasks -> Recovery kit: ask for one (passphrase typed here,
    sealed for the agent), see whether it is ready, download it once."""
    policy.require(request.user, "system.run_task")
    return _recovery_kit(request)


@fresh_mfa.required
@sensitive_variables("passphrase", "sealed")
def _recovery_kit(request):
    kits.expire_unclaimed()
    form = KitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        passphrase = form.cleaned_data["passphrase"]
        problem = kits.passphrase_problem(passphrase, form.cleaned_data["again"])
        try:
            if problem:
                raise host_tasks.HostTaskRefused(problem)
            try:
                sealed = agent_seal.seal(passphrase)
            except agent_seal.SealError as exc:
                raise host_tasks.HostTaskRefused(str(exc)) from exc
            task = browser_ops.request(
                request.user,
                Kind.RECOVERY_KIT,
                request=request,
                confirmation="on",
                sealed_input=sealed,
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request, _requested_words(task, browser_ops.GUARDED[Kind.RECOVERY_KIT])
            )
            return redirect(_kit_next(request))
        form = KitForm()
    st = kits.status()
    return render(
        request,
        "core/recovery_kit.html",
        {
            "form": form,
            "st": st,
            "ready": kits.ready_for(request.user),
            "waiting": [HistoryRow(t) for t in browser_ops.pending(Kind.RECOVERY_KIT)],
            "current": HistoryRow(host_tasks.current()) if host_tasks.current() else None,
            "history": _rows(Kind.RECOVERY_KIT),
            "alone": browser_ops.approves_alone(request.user, request),
            "setup_mode": browser_ops.setup_mode(),
            "seal_ready": agent_seal.available(),
            "next": "setup" if request.GET.get("next") == "setup" else "",
            "agent_warning": _agent_warning(),
            "read_key": offsite.read_only_configured(),
        },
    )


@login_required
def recovery_kit_download(request, pk):
    """POST only: the encrypted kit once, as a text file or a printable
    QR sheet (ciphertext only either way)."""
    policy.require(request.user, "system.run_task")
    if request.method != "POST":
        return redirect("recovery_kit")
    return _recovery_kit_download(request, pk)


@fresh_mfa.required
def _recovery_kit_download(request, pk):
    task = get_object_or_404(HostTask, pk=pk, kind=Kind.RECOVERY_KIT)
    try:
        armored = kits.take(request.user, task, request=request)
    except host_tasks.HostTaskRefused as exc:
        messages.error(request, str(exc))
        return redirect("recovery_kit")
    stamp = (task.finished_at or task.requested_at).strftime("%Y-%m-%d")
    if request.POST.get("format") == "qr":
        response = render(
            request,
            "core/recovery_kit_qr.html",
            {"codes": kits.qr_svgs(armored), "armored": armored, "stamp": stamp},
        )
    else:
        response = HttpResponse(armored, content_type="text/plain; charset=us-ascii")
        response["Content-Disposition"] = f'attachment; filename="hoa-recovery-kit-{stamp}.txt"'
    response["Cache-Control"] = "no-store"
    return response


# --- The printed emergency access sheet (D-EMERGENCY-SHEET) -----------------------------


@login_required
def emergency_sheet(request):
    """Is the paper in the envelope still right? A sysadmin prints a new one;
    a sysadmin or a board member confirms it is there, or still right."""
    from core import emergency_sheet as sheets

    policy.require(request.user, "system.view_tasks")
    if request.method == "POST":
        try:
            sheets.confirm(
                request.user,
                request.POST.get("sheet", ""),
                request.POST.get("kind", ""),
                request=request,
            )
        except sheets.SheetError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Recorded. Thank you.")
        return redirect("emergency_sheet")
    return render(
        request,
        "core/emergency_sheet.html",
        {
            "st": sheets.status(ask_restored=True),
            "can_print": policy.can(request.user, "system.run_task"),
            "can_confirm": policy.can(request.user, "system.confirm_emergency_sheet"),
            "kit": kits.status(),
            "typed": sheets.has_answers(words=True),
            "check_months": sheets.CHECK_DAYS // 30,
            "events": sheets.EmergencySheetEvent.objects.exclude(
                kind=sheets.Kind.REMINDED
            ).select_related("sheet", "by")[:10],
        },
    )


@login_required
def emergency_sheet_print(request):
    """POST only: a new numbered sheet as a PDF. No password is on it and the
    file is not kept. Once it says where things are kept, a fresh check comes first."""
    from core import emergency_sheet as sheets

    policy.require(request.user, "system.run_task")
    # Asked for on a GET, then back to the page to print: a download sent again after the
    # check would leave the person on a page that offers to send it once more.
    guarded = sheets.has_answers()
    fresh = not guarded or fresh_mfa.is_fresh(request)
    if request.method != "POST":
        if not fresh:
            return fresh_mfa.ask(request)
        if guarded:
            messages.info(request, "Confirmed. Now press Print emergency sheet.")
        return redirect("emergency_sheet")
    if not fresh:
        return redirect("emergency_sheet_print")
    try:
        sheet, data = sheets.print_sheet(request.user, request=request)
    except sheets.SheetError as exc:
        messages.error(request, str(exc))
        return redirect("emergency_sheet")
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="emergency-sheet-{sheet.number}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response


def _as_typed(line, answer):
    """A line drawn again after a refused save; one no key opens stays marked until typed."""
    readable = line.answer.readable or bool(answer.text) or answer.unused
    return replace(line, answer=replace(answer, readable=readable))


def _listed_answers(sheets):
    return [line.answer for _title, lines in sheets.lines_to_fill()[0] for line in lines]


LINES_OPENED = "emergency_lines_opened"


@sensitive_post_parameters()
@login_required
def emergency_sheet_lines(request):
    """Type in where each login is kept (owner 2026-12-24). Opening the page asks for a
    fresh check, because it shows what is saved. Saving does not ask again, so a long
    form is never lost, and its answer shows only what was just typed."""
    from core import emergency_answers
    from core import emergency_sheet as sheets

    policy.require(request.user, "system.run_task")
    if request.method != "POST" and not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request)
    groups, seen = sheets.lines_to_fill()
    error, problems = "", {}
    # Saved lines carry a mark only the opened page knows (``seen``). Before the first ones
    # there is none, so the session says that the page was opened after a check (#643).
    if request.method != "POST":
        request.session[LINES_OPENED] = True
        if seen:
            sheets.record_seen(request.user, request=request)
    elif not (seen or request.session.get(LINES_OPENED) or fresh_mfa.is_fresh(request)):
        messages.error(request, "Nothing was saved. Confirm it's you, then type the lines.")
        return redirect("emergency_sheet_lines")
    if request.method == "POST":
        typed = {
            line.slot: emergency_answers.Answer(
                text=""
                if f"unused-{line.slot}" in request.POST
                else " ".join(request.POST.get(f"line-{line.slot}", "").split()),
                unused=f"unused-{line.slot}" in request.POST,
            )
            for _title, lines in groups
            for line in lines
            if f"line-{line.slot}" in request.POST
        }
        seen = request.POST.get("seen", "")
        try:
            changed = sheets.save_answers(request.user, typed, seen=seen, request=request)
        except emergency_answers.AnswerError as exc:
            error, problems = str(exc), exc.problems
            # Only the lines that were on the form: one listed since then would look empty,
            # and the next save would empty it.
            groups = [
                (title, [_as_typed(line, typed[line.slot]) for line in lines if line.slot in typed])
                for title, lines in groups
            ]
        else:
            request.session.pop(LINES_OPENED, None)
            if any(not a.readable for a in _listed_answers(sheets)):
                messages.warning(
                    request,
                    "Some lines can't be opened any more. Type the marked ones again before "
                    "you print a new sheet.",
                )
                return redirect("emergency_sheet_lines")
            messages.success(
                request,
                "Saved. Print a new sheet and put it in the envelope."
                if changed
                else "Nothing changed.",
            )
            return redirect("emergency_sheet")
    response = render(
        request,
        "core/emergency_sheet_lines.html",
        {
            "groups": [
                (title, [(line, problems.get(line.slot, "")) for line in lines])
                for title, lines in groups
                if lines
            ],
            "seen": seen,
            "error": error,
            "max_chars": emergency_answers.MAX_CHARS,
        },
    )
    response["Cache-Control"] = "private, no-store"
    return response


class KitRestoreForm(forms.Form):
    kit = forms.FileField(label="Recovery kit file")
    passphrase = forms.CharField(
        label="Its passphrase",
        max_length=300,
        strip=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
    )
    confirm = forms.CharField(
        label="Type RESTORE to confirm",
        max_length=20,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )


@sensitive_post_parameters()
@login_required
def recovery_kit_restore(request):
    """Server tasks -> Restore from a recovery kit (a new server): the kit
    file (ciphertext) and its passphrase (sealed for the agent); the agent
    opens it and puts the keys in place."""
    policy.require(request.user, "system.run_task")
    return _recovery_kit_restore(request)


@fresh_mfa.required
@sensitive_variables("passphrase", "sealed")
def _recovery_kit_restore(request):
    form = KitRestoreForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            text = kits.check_upload(form.cleaned_data["kit"].read(30001))
            passphrase = form.cleaned_data["passphrase"]
            try:
                sealed = agent_seal.seal(passphrase)
            except agent_seal.SealError as exc:
                raise host_tasks.HostTaskRefused(str(exc)) from exc
            task = browser_ops.request(
                request.user,
                Kind.RESTORE_KIT,
                request=request,
                confirmation=form.cleaned_data["confirm"].strip(),
                sealed_input=sealed,
                payload=text,
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _requested_words(task, browser_ops.GUARDED[Kind.RESTORE_KIT]))
            return redirect("host_task_detail", pk=task.pk)
        form = KitRestoreForm()
    return render(
        request,
        "core/recovery_kit_restore.html",
        {
            "form": form,
            "spec": browser_ops.GUARDED[Kind.RESTORE_KIT],
            "history": _rows(Kind.RESTORE_KIT),
            "seal_ready": agent_seal.available(),
            "agent_warning": _agent_warning(),
            "restore_problem": kits.restore_problem(),
        },
    )


# --- File store -----------------------------------------------------------------------


@login_required
def file_store_page(request):
    """Server tasks -> File store: where files live, Move to R2, Move back,
    Remove the local copies; progress of a move while it runs."""
    policy.require(request.user, "system.run_task")
    return _file_store_page(request)


def _file_store_page(request):
    if request.method == "POST":
        kind = request.POST.get("kind", "")
        if kind not in (Kind.FILES_TO_R2, Kind.FILES_TO_LOCAL, Kind.FILES_REMOVE_LOCAL):
            raise Http404
        # D168: moving files is routine; removing the local copies (a
        # deletion) asks for a fresh check.
        if browser_ops.GUARDED[kind].fresh and not fresh_mfa.is_fresh(request):
            return fresh_mfa.ask(request)
        try:
            task = browser_ops.request(
                request.user,
                kind,
                request=request,
                confirmation=request.POST.get("confirm", "").strip(),
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _requested_words(task, browser_ops.GUARDED[kind]))
        return redirect("file_store")
    kinds = (Kind.FILES_TO_R2, Kind.FILES_TO_LOCAL, Kind.FILES_REMOVE_LOCAL)
    status = host_tasks.current()
    return render(
        request,
        "core/file_store.html",
        {
            "st": file_store.status(),
            "actions": [
                {
                    "spec": browser_ops.GUARDED[k],
                    "problem": browser_ops.offered_problem(k),
                }
                for k in kinds
            ],
            "current": HistoryRow(status) if status and status.kind in kinds else None,
            "waiting": [HistoryRow(t) for t in browser_ops.pending() if t.kind in kinds],
            "history": [HistoryRow(t) for t in HostTask.objects.filter(kind__in=kinds)[:8]],
            "agent_warning": _agent_warning(status),
        },
    )


# --- Restart the server -----------------------------------------------------------------


@login_required
def server_reboot(request):
    """Server tasks -> Restart the server (D136): now or in the next
    restart window; sysadmins, RESTART typed (no fresh check, D168)."""
    policy.require(request.user, "system.run_task")
    return _server_reboot(request)


def _server_reboot(request):
    from core import busy, restart_window

    spec = browser_ops.GUARDED[Kind.REBOOT_SERVER]
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "cancel":
                task = HostTask.objects.filter(
                    kind=Kind.REBOOT_SERVER, state=HostTask.State.SCHEDULED
                ).first()
                if task is None:
                    raise host_tasks.HostTaskRefused("No restart is scheduled.")
                browser_ops.decide(request.user, task, "cancel", request=request)
                messages.success(request, "The scheduled restart was canceled.")
            else:
                when = request.POST.get("when", "now")
                if when not in ("now", "tonight"):
                    raise Http404
                if when == "now" and (why := busy.refusal(request, "The server was not restarted")):
                    raise host_tasks.HostTaskRefused(why)
                task = browser_ops.request(
                    request.user,
                    Kind.REBOOT_SERVER,
                    request=request,
                    confirmation=request.POST.get("confirm", "").strip(),
                    run_after=restart_window.next_start() if when == "tonight" else None,
                )
                messages.success(
                    request,
                    "Restart scheduled for "
                    + timezone_label(task.run_after)
                    + ". The board was told."
                    if task.run_after
                    else "Restart requested: the server restarts within a couple of minutes, "
                    "or once the background jobs that are running are done (at most 20 "
                    "minutes more). This page shows when it is back.",
                )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        return redirect("server_reboot")
    return render(
        request,
        "core/server_reboot.html",
        {
            "spec": spec,
            "st": browser_ops.reboot_status(),
            "busy_now": busy.current(request),
            "tonight": restart_window.next_start(),
            "running": restart_window.running_words(),
            "history": _rows(Kind.REBOOT_SERVER),
            "agent_warning": _agent_warning(),
        },
    )


def timezone_label(at) -> str:
    from django.utils import timezone

    return timezone.localtime(at).strftime("%b %-d at %-I:%M %p")


# --- Repair: when the server's agent or host security is missing ------------------------


@login_required
def system_repair(request):
    """System status -> Repair: which channels to the server answer; repair
    the update agent through the health timer, or the health timer through
    the agent; when neither answers, the one-time install command (only
    here, only for sysadmins)."""
    policy.require(request.user, "system.run_task")
    channels = browser_ops.server_channels()
    if request.method == "POST":
        kind = request.POST.get("kind", "")
        if kind not in (Kind.REPAIR_AGENT, Kind.REPAIR_HEALTH_TIMER):
            raise Http404
        try:
            browser_ops.request(request.user, kind, request=request, confirmation="on")
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Repair requested. "
                + (
                    "The health check timer picks it up within 10 minutes."
                    if kind == Kind.REPAIR_AGENT and not channels["agent"]
                    else "The server's agent starts it within a minute."
                ),
            )
        return redirect("system_repair")
    from core.views import host_security_rows

    return render(
        request,
        "core/system_repair.html",
        {
            "channels": channels,
            "host_security": host_security_rows(),
            "history": [
                HistoryRow(t)
                for t in HostTask.objects.filter(
                    kind__in=(Kind.REPAIR_AGENT, Kind.REPAIR_HEALTH_TIMER, Kind.HARDEN_HOST)
                )[:6]
            ],
        },
    )


# --- The disaster recovery test (D137) ----------------------------------------------


@login_required
def dr_test_page(request):
    """Server tasks -> Disaster recovery test: the quarterly test's schedule
    and results, and Run one now (sysadmins, no fresh check (D168), TEST
    typed). Owners, the manager, the auditor and the board get 403; the
    board sees the results on Server tasks and in its email."""
    policy.require(request.user, "system.run_task")
    return _dr_test_page(request)


def _dr_test_page(request):
    from core import dr_test
    from core.models import DrTest

    spec = browser_ops.GUARDED[Kind.DR_TEST]
    if request.method == "POST":
        try:
            dr_test.request_now(
                request.user,
                request=request,
                confirmation=request.POST.get("confirm", "").strip(),
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Disaster recovery test requested: the server starts it within a minute and "
                "this page shows the result when it is done (usually a few minutes). The "
                "sysadmins and the board are emailed the result.",
            )
        return redirect("dr_test")
    tests = list(DrTest.objects.all()[:12])
    return render(
        request,
        "core/dr_test.html",
        {
            "spec": spec,
            "ov": dr_test.overview(),
            "tests": [{"dr": t, "lines": _dr_check_rows(t)} for t in tests],
            "current": HistoryRow(host_tasks.current()) if host_tasks.current() else None,
            "agent_warning": _agent_warning(),
            "word": dr_test.CONFIRM_WORD,
        },
    )


def _dr_check_rows(dr) -> list[dict]:
    from core import dr_test

    return [
        {"label": label, "ok": dr.checks[name]["ok"], "detail": dr.checks[name]["detail"]}
        for name, label in dr_test.CHECKS.items()
        if name in dr.checks
    ]


# --- Back up now (0.52.0) -------------------------------------------------------------


@login_required
def backup_now_page(request):
    """Server tasks -> Back up now: a backup straight away, the same as the
    scheduled one (sysadmins, no fresh check (D168), BACKUP typed). Owners,
    the manager, the auditor and the board get 403; the board sees the
    history on Server tasks."""
    policy.require(request.user, "system.run_task")
    return _backup_now_page(request)


def _backup_now_page(request):
    from core import backup_now

    spec = browser_ops.GUARDED[Kind.BACKUP]
    if request.method == "POST":
        try:
            backup_now.request_now(
                request.user,
                request=request,
                confirmation=request.POST.get("confirm", "").strip(),
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Backup requested: the server starts it within a minute and this page shows "
                "the result when it is done (usually a few minutes). You and the sysadmins are "
                "emailed the result.",
            )
        return redirect("backup_now")
    status = host_tasks.current()
    return render(
        request,
        "core/backup_now.html",
        {
            "spec": spec,
            "word": backup_now.CONFIRM_WORD,
            "problem": backup_now.preflight_problem(),
            "current": HistoryRow(status) if status else None,
            "history": _rows(Kind.BACKUP),
            "backups": host_tasks.backups_overview(),
            "agent_warning": _agent_warning(status),
        },
    )


# --- Make this the production site (D178) ----------------------------------------------


@login_required
def make_production_page(request):
    """Server tasks -> Make this the production site: what changes, what
    blocks it, PRODUCTION typed, a fresh passkey or authenticator check.
    Sysadmins only; offered only on a POC install that is not the test box
    (404 elsewhere, and once the switch is done)."""
    from core import make_production

    policy.require(request.user, "system.run_task")
    if not make_production.offered():
        raise Http404
    if not fresh_mfa.is_fresh(request):
        return fresh_mfa.ask(request)
    spec = browser_ops.GUARDED[Kind.MAKE_PRODUCTION]
    if request.method == "POST":
        try:
            task = make_production.request_switch(
                request.user,
                request=request,
                confirmation=request.POST.get("confirm", "").strip(),
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
            return redirect("make_production")
        messages.success(
            request,
            "Requested: the pre-launch message hold is on and the server starts the switch within "
            "a minute. This page shows the result; the board was told.",
        )
        return redirect("host_task_detail", pk=task.pk)
    status = host_tasks.current()
    return render(
        request,
        "core/make_production.html",
        {
            "spec": spec,
            "word": make_production.CONFIRM_WORD,
            "checks": make_production.checks(),
            "problem": make_production.preflight_problem(),
            "history": _rows(Kind.MAKE_PRODUCTION),
            "agent_warning": _agent_warning(status),
        },
    )


# --- Use preview of the next release (D198) --------------------------------------------


@login_required
def preview_page(request):
    """System status / Server tasks -> Use preview: the preview the server
    would install (version, commit, when it was published, the draft notes),
    the warning with a Backup now link, then a fresh passkey or authenticator
    check and one tick. Sysadmins only; 404 on the production stage."""
    from core import approval_rules, release_preview

    policy.require(request.user, "system.run_task")
    if not release_preview.offered():
        raise Http404
    if approval_rules.fresh_on(release_preview.RULE) and not approval_rules.is_fresh(
        release_preview.RULE, request
    ):
        return fresh_mfa.ask(request)
    if request.method == "POST":
        try:
            task = release_preview.request_install(
                request.user,
                request=request,
                commit=request.POST.get("commit", "").strip(),
                confirmation=request.POST.get("confirm", "").strip(),
            )
        except host_tasks.HostTaskRefused as exc:
            messages.error(request, str(exc))
            return redirect("system_preview")
        messages.success(
            request,
            "Waiting for another sysadmin or a board member to approve it; the board was told."
            if task.state == HostTask.State.APPROVAL
            else "Requested: the server installs the preview within a minute and takes a few "
            "minutes. This page shows the result; the board was told.",
        )
        return redirect("host_task_detail", pk=task.pk)
    status = host_tasks.current()
    offer = release_preview.available()
    return render(
        request,
        "core/release_preview.html",
        {
            "spec": browser_ops.GUARDED[Kind.INSTALL_PREVIEW],
            "offer": offer,
            "running": release_preview.running(),
            "problem": release_preview.preflight_problem(offer),
            "warning": release_preview.WARNING,
            "migrations_warning": release_preview.MIGRATIONS_WARNING,
            "second": approval_rules.needs_second(release_preview.RULE),
            "history": _rows(Kind.INSTALL_PREVIEW),
            "agent_warning": _agent_warning(status),
        },
    )
