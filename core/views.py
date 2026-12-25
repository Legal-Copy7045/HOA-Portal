from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.http import HttpRequest, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from community import site_time
from core import auto_install, environment, overnight, policy, release_preview
from core.health import CLEARABLE as health_clearable
from core.health import SCAN_ALERT_MINUTES, SCAN_STUCK_MINUTES, run_checks
from core.health import resources as health_resources
from core.site_name import short_name


@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Liveness/readiness probe. Reveals nothing beyond up/down."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        from core.errors import HEALTHZ_DB_DOWN, label_error

        label_error(request, HEALTHZ_DB_DOWN)
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


def hub_variant(dash: dict, mode: str) -> str:
    """Which guided hub the dashboard draws: "board" (Board Mode, or staff with
    no home), "home" (Homeowner Mode, or an owner), "auditor" (the auditor's
    read-only start, 0.69.0) or "" (a sysadmin-only login, a former owner:
    their own cards). One mode at a time (owner 2026-12-03); the mode is
    presentation only (D116): it never decides what may be seen."""
    if dash.get("auditor_start") is not None and (not dash.get("parts") or mode == "board"):
        return "auditor"
    if dash.get("parts"):
        return mode
    if dash.get("week") is not None:
        return "board"
    if dash.get("home"):
        return "home"
    return ""


def _open_on_reviews(request) -> None:
    """A committee member who also owns a home opens on their reviews when any
    wait (owner 2026-12-03, WD-BOARD-011); with none waiting and something at
    home, the first dashboard of a session opens on My home. A choice already
    made (the switch, a page of one side) is never overridden."""
    from core import navigation
    from core.my_items import side_stats

    groups = policy.roles_for(request.user).groups
    if (
        request.method != "GET"
        or not navigation.has_toggle(groups)
        or navigation.mode_name(groups) != navigation.COMMITTEE
    ):
        return
    navigation.current_mode(request, groups)
    if getattr(request, "_ui_mode_chosen", True):
        return
    stats = side_stats(request)
    if not stats[navigation.BOARD_MODE]["n"] and stats[navigation.HOME_MODE]["n"]:
        request._ui_mode = navigation.HOME_MODE


def home(request):
    if not request.user.is_authenticated:
        return render(request, "home.html", {})
    # D183: a delivery choice reset on becoming an owner is asked once, at
    # the first page after signing in ("Skip for now" comes back here).
    from community.services import ASK_DELIVERY, delivery_reset_due

    if request.session.pop(ASK_DELIVERY, False) and delivery_reset_due(request.user):
        return redirect("notice_choice")
    from core import dashboard, navigation

    hour = timezone.localtime().hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    _open_on_reviews(request)
    dash = dashboard.build(request.user, request)
    # One dashboard per mode (owner 2026-12-03, D116): only the current mode's
    # block is drawn; the switch moves between them. Nothing is dropped from
    # My items.
    mode = navigation.current_mode(request)
    if mode and dash.get("parts"):
        dash["parts"] = [p for p in dash["parts"] if p["key"] == mode]
    dash["variant"] = hub_variant(dash, mode)
    # The heading's count: the side drawn, or everything for a login with one
    # side; My items' own numbers.
    side = mode if dash.get("parts") else "all"
    dash["head"] = (dash.get("need") or {}).get(side)
    # Encourage stronger sign-in (owner 2026-12-07): a homeowner on phone codes
    # only sees a note after signing in (hidden for 30 days on request).
    from accounts import reminders, stronger_signin

    stronger = None
    if stronger_signin.notice_due(request.user, request):
        stronger = {"why": stronger_signin.WHY, "key": reminders.STRONGER_SIGNIN}
    # D-PAPERFEE (owner 2026-12-17): the paper fee's notice period, dismissable.
    from comms import paper_fee
    from community import weather_now
    from ledger import go_live

    # G3 (owner 2026-12-21): before the portal's first charge, owners read
    # when it starts and to keep paying as they do today (the home side only).
    first_charge = "" if mode == navigation.BOARD_MODE else go_live.owner_banner(request.user)

    return render(
        request,
        "home.html",
        {
            "dash": dash,
            "greeting": greeting,
            "stronger": stronger,
            "paper_fee_notice": paper_fee.dashboard_notice(request.user),
            "first_charge_banner": first_charge,
            # D-WEATHER-WIDGET: the weather card, from the cache only (never the service).
            "weather_card": weather_now.widget(request.user),
        },
    )


def _update_status():
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    if status is None:
        return None
    agent_ok = bool(
        status.agent_seen_at
        and status.agent_seen_at > timezone.now() - __import__("datetime").timedelta(minutes=5)
    )
    host = _host_security(status.host_security)
    from django.conf import settings as dj_settings

    from core.server_task_views import release_is_older

    return {
        "s": status,
        # 0.91.2 (D206): the release on offer is older than the running code.
        "older": bool(status.behind)
        and release_is_older((status.latest_version or "").strip(), dj_settings.APP_RELEASE),
        "agent_ok": agent_ok,
        "changes": status.changes.splitlines()[:10],
        "host": host,
        "host_problem": bool(host) and any(ok is False for _, _, ok in host),
        "host_hint": _host_hint(host),
        "host_waiting": bool(host) and any(ok is None for _, _, ok in host),
    }


# Host security services the VM agent reports (infra/poc/harden-host.sh).
# Livepatch is folded into the "Kernel live patching" row with Ubuntu Pro
# (one row for one thing, owner report 2026-12-01).
HOST_SECURITY_SERVICES = [
    ("updates", "Security updates"),
    ("livepatch", "Kernel live patching"),
    ("auditd", "Audit log"),
    ("integrity", "File integrity check"),
    ("falco", "Falco monitoring"),
    ("alerts", "Alert emails"),
    ("egress", "Outbound firewall"),
]
HOST_WAITING = "Waiting for the server's next report"
# A value missing from the agent's report is usually a report caught half
# written (right after a restart or an update); it counts as a problem only
# once the agent has been reporting this long without it.
HOST_MISSING_GRACE_MINUTES = 10


def _reports_since(states):
    """When the agent started keeping its report (epoch seconds, written by
    infra/poc/portal-agent.sh), or None."""
    import datetime

    raw = str(states.get("reports_since") or "")
    if not raw.isdigit():
        return None
    return datetime.datetime.fromtimestamp(int(raw), tz=datetime.UTC)


def _missing_for_long(states, now):
    import datetime

    since = _reports_since(states)
    return bool(since and now - since > datetime.timedelta(minutes=HOST_MISSING_GRACE_MINUTES))


def _kernel_live_patching(states, now):
    """One row for Ubuntu Pro and the Livepatch service (D136)."""
    import re

    def word(key):
        value = str(states.get(key) or "")
        return value if re.fullmatch(r"[a-z-]{1,30}", value) else ""

    pro, live, service = word("pro"), word("livepatch_state"), word("livepatch")
    if pro == "attached" and live == "enabled":
        return "on", True
    if pro == "attached":
        return "off", False
    if pro:
        return "not attached", False
    if not _missing_for_long(states, now):
        return HOST_WAITING, None
    if service == "active":
        return (
            "Livepatch running, Ubuntu Pro status not reported yet — re-apply host security",
            False,
        )
    return "not reported", False


def _host_security(states, now=None):
    """[(label, state, ok)] for the System status card; None before the
    hardening script has run (nothing reported active). ``ok`` is True (on),
    False (needs attention) or None (waiting for the server's next report:
    the value is missing from the agent's latest report, shown neutrally)."""
    states = states if isinstance(states, dict) else {}
    if not states:
        return None
    from core import host_report

    now = now or timezone.now()
    long_missing = _missing_for_long(states, now)
    rows = []
    for key, label in HOST_SECURITY_SERVICES:
        if key == "livepatch":
            state, ok = _kernel_live_patching(states, now)
            # Both halves of the row must be current (EXP-003, 0.56.0 review).
            stale = host_report.stale_minutes(states, "pro", now) or host_report.stale_minutes(
                states, "livepatch", now
            )
            if stale and ok is not None:
                state, ok = host_report.stale_words(stale, state), False
            rows.append((label, state, ok))
            continue
        value = str(states.get(key) or "")
        stale = host_report.stale_minutes(states, key, now) if value else None
        if stale:
            # The last good value of a step that keeps failing (EXP-003): never
            # shown as the server's current state.
            rows.append((label, host_report.stale_words(stale, value), False))
            continue
        if not value:
            rows.append(
                (
                    label,
                    "not reported" if long_missing else HOST_WAITING,
                    False if long_missing else None,
                )
            )
        elif value == "absent":
            rows.append((label, "not installed", False))
        else:
            rows.append((label, value[:20], value == "active"))
    if not any(
        ok is not False or state.startswith("stale,")
        for label, state, ok in rows
        if label != "Kernel live patching"
    ):
        return None
    return rows


def _host_hint(rows):
    """What fixes the card's problems (D117: a page, never a command), or ""."""
    if not rows or not any(ok is False for _, _, ok in rows):
        return ""
    if ("Outbound firewall", "not installed", False) in rows:
        return "installs"
    return "repairs"


def host_security_rows():
    """The Host security card's rows from the agent's last report (D136
    Repair page), or None."""
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    return _host_security(status.host_security if status else {})


def next_update_window(now=None):
    """The next UPDATE_NIGHTLY_HOUR:00 in the site's time zone (D38)."""
    import datetime

    now = timezone.localtime(now or timezone.now())
    at = now.replace(hour=settings.UPDATE_NIGHTLY_HOUR, minute=0, second=0, microsecond=0)
    if at <= now:
        at = timezone.make_aware(
            datetime.datetime.combine(
                now.date() + datetime.timedelta(days=1),
                datetime.time(settings.UPDATE_NIGHTLY_HOUR),
            )
        )
    return at


def _update_back(request, default="system_status"):
    """Where an update action returns: the Updates area when the form came
    from there (``next=updates``, D-SYSADMIN; ``server_tasks`` from before
    still works), otherwise ``default``. Only these known pages are ever
    honored, never a URL taken from the form."""
    from django.shortcuts import redirect

    next_ = request.POST.get("next") or request.GET.get("next")
    if next_ == "updates":
        return redirect("sysadmin_area", slug="updates")
    return redirect("server_tasks" if next_ == "server_tasks" else default)


def _update_action(request, action, review=None):
    """Ask the VM's update agent to check GitHub, or to install the update.
    The web app never touches the server itself: it records the request and
    the agent on the host acts within a minute (decision D25). Installing or
    scheduling needs ``review``: the release notes page the person confirmed
    (``system_update_review``, D141); without it the request goes there."""
    from django.contrib import messages
    from django.db import transaction
    from django.shortcuts import redirect

    from audit.services import record_event
    from core import demo_mode
    from core.models import UpdateStatus

    demo_mode.refuse_switched(request)
    if action in ("install_update", "schedule_update"):
        # Releases test-first (D132): with releases.require_test_soak_hours
        # set, a release the test box has not run for that long is refused
        # (the VM agent checks again just before installing).
        from core import testcopy

        offered = UpdateStatus.objects.filter(pk=1).values_list("latest_version", flat=True)
        refusal = testcopy.soak_refusal((offered.first() or "").strip())
        if refusal:
            messages.error(request, refusal)
            record_event(
                "system.install_refused",
                actor=request.user,
                request=request,
                outcome="denied",
                metadata={"reason": "test_soak", "requested": action},
            )
            return _update_back(request)
    if action in ("install_update", "schedule_update") and review is None:
        return redirect("system_update_review")
    metadata: dict = {}
    if review is not None:
        metadata = {
            "versions": ",".join(review.versions)[:190],
            "notes_available": review.available,
            "notes_confirmed": True,
        }
    with transaction.atomic():
        UpdateStatus.get()
        status = UpdateStatus.objects.select_for_update().get(pk=1)
        if action == "check_updates":
            status.check_requested_at = timezone.now()
            status.save(update_fields=["check_requested_at"])
            messages.success(request, "Checking for updates: refresh in a minute.")
        elif action == "cancel_schedule":
            if status.state == "scheduled":
                status.state = "idle"
                status.scheduled_for = None
                status.state_changed_at = timezone.now()
                fields = ["state", "scheduled_for", "state_changed_at"]
                if status.overnight_commit or overnight.approval():
                    # Whoever put it down for tonight, a person said no: the portal leaves
                    # this release to people from now on (D-AUTO-RELEASE).
                    status.auto_install_commit = status.overnight_commit or status.latest_commit
                    status.overnight_commit = ""
                    fields += ["auto_install_commit", "overnight_commit"]
                status.save(update_fields=fields)
                messages.success(request, "Tonight's update is canceled.")
            else:
                messages.info(request, "No update is scheduled.")
        elif status.state in ("requested", "running"):
            messages.info(request, "An update is already on its way.")
        elif not status.behind:
            messages.info(request, "The portal is already up to date.")
        elif action == "schedule_update":
            status.state = "scheduled"
            status.auto_requested = False  # a person asked (D-AUTOINSTALL)
            status.overnight_commit = status.overnight_note = ""
            status.scheduled_for = next_update_window()
            status.state_changed_at = timezone.now()
            status.requested_by = request.user
            status.message = ""
            status.save(
                update_fields=[
                    "state",
                    "scheduled_for",
                    "state_changed_at",
                    "requested_by",
                    "message",
                    "auto_requested",
                    "overnight_commit",
                    "overnight_note",
                ]
            )
            when = timezone.localtime(status.scheduled_for)
            messages.success(
                request,
                f"The update will install at {when:%-I:%M %p} on {when:%b %-d} "
                "(the newest version at that time). You can cancel it until then.",
            )
            metadata["at"] = when.isoformat(timespec="minutes")
        else:
            status.state = "requested"
            status.auto_requested = False  # a person asked (D-AUTOINSTALL)
            status.overnight_commit = status.overnight_note = ""
            status.scheduled_for = None
            status.state_changed_at = timezone.now()
            status.requested_by = request.user
            status.message = ""
            status.save(
                update_fields=[
                    "state",
                    "scheduled_for",
                    "state_changed_at",
                    "requested_by",
                    "message",
                    "auto_requested",
                    "overnight_commit",
                    "overnight_note",
                ]
            )
            messages.success(
                request,
                "Update requested. It starts within a minute and takes a few minutes; "
                "the site may be unavailable for a few seconds at the end.",
            )
    record_event(f"system.{action}", actor=request.user, request=request, metadata=metadata)
    # Server tasks' Portal update card comes back there (0.72.1).
    return _update_back(request)


def _auto_install_action(request):
    """Install new releases automatically: on or off (D-AUTOINSTALL), test
    systems only; ``core.auto_install`` decides and audits."""
    from django.contrib import messages

    from core import auto_install, demo_mode

    demo_mode.refuse_switched(request)
    on = request.POST.get("on") == "yes"
    if on and auto_install.offered():
        from core import approval_rules, fresh_mfa

        # Its approval rule (owner 2026-12-11): a fresh passkey or authenticator
        # check to turn it on; back here afterwards to press it again.
        if approval_rules.fresh_on(auto_install.RULE) and not approval_rules.is_fresh(
            auto_install.RULE, request
        ):
            return fresh_mfa.ask(request)
    try:
        auto_install.set_auto_install(request.user, on, request=request)
    except auto_install.AutoInstallRefused as exc:
        messages.error(request, str(exc))
        return _update_back(request)
    if on:
        messages.success(
            request,
            "New releases will install automatically on this test system, within about 15 "
            "minutes of being released (the one on offer now too, unless it was already tried).",
        )
    else:
        messages.success(request, "Automatic installs are off. Releases install when you ask.")
    return _update_back(request)


@login_required
@require_POST
def update_hold(request):
    """Hold the portal's own overnight installs, or let them go on (D-AUTO-RELEASE), from
    Automations (the board) or System administration, Updates (a sysadmin)."""
    from django.contrib import messages

    from core import demo_mode

    policy.require(request.user, overnight.HOLD)
    demo_mode.refuse_switched(request)
    on = request.POST.get("on") == "yes"
    overnight.set_hold(request.user, on, reason=request.POST.get("reason", ""), request=request)
    messages.success(
        request,
        "Updates are on hold. Nothing installs by itself until somebody lets them go on."
        if on
        else "Updates go on. The next one is planned when it is ready.",
    )
    if request.POST.get("next") == "automations":
        return redirect(reverse("automations") + f"#{overnight.KIND}")
    return redirect("sysadmin_area", slug="updates")


@login_required
def system_update_review(request):
    """Review the release notes, then install (D141). Same permission as
    System status; the install itself is ``_update_action``, which this page
    calls only when the box is ticked and the notes shown are still the
    newest. A scheduled install shows the same page; cancelling needs none."""
    from django.contrib import messages
    from django.shortcuts import redirect

    from core import busy, update_notes
    from core.models import UpdateStatus

    policy.require(request.user, "system.view_status")
    status = UpdateStatus.objects.filter(pk=1).first() or UpdateStatus()
    # D-SYSADMIN: opened from the Updates area (``server_tasks`` from before).
    back = (
        "updates"
        if (request.POST.get("next") or request.GET.get("next")) in ("updates", "server_tasks")
        else ""
    )
    if not status.behind:
        if request.method == "POST":
            messages.info(request, "The portal is already up to date.")
            return _update_back(request)
        return render(request, "core/system_update_review.html", {"review": None, "back": back})
    rev = update_notes.review(status)
    error = ""
    if request.method == "POST":
        from core import demo_mode

        demo_mode.refuse_switched(request)
        action = request.POST.get("action")
        if action not in ("install_update", "schedule_update"):
            return redirect(
                f"{reverse('system_update_review')}?next=updates"
                if back
                else "system_update_review"
            )
        if request.POST.get("confirm_notes") != "yes":
            error = (
                "Check the box to say you have read the release notes, then choose when to install."
            )
        elif request.POST.get("latest_version", "") != rev.latest:
            error = "A newer version was found while you were reading. Read the notes below again."
        elif action == "install_update" and (
            why := busy.refusal(request, "The update was not installed")
        ):
            error = why
        else:
            return _update_action(request, action, review=rev)
    return render(
        request,
        "core/system_update_review.html",
        {
            "review": rev,
            "back": back,
            "update": status,
            "error": error,
            "nightly_hour_label": f"{settings.UPDATE_NIGHTLY_HOUR % 12 or 12}:00 "
            f"{'am' if settings.UPDATE_NIGHTLY_HOUR < 12 else 'pm'}",
            "busy": status.state in ("requested", "running"),
            "busy_now": busy.current(request),
            "scheduled": status.state == "scheduled",
        },
        status=400 if error else 200,
    )


def _send_test_email(request):
    """Only to the signed-in person's own address, so the button cannot be
    used to email anyone else. Audited."""
    from django.contrib import messages
    from django.core.mail import send_mail
    from django.shortcuts import redirect

    from audit.services import record_event
    from comms import email_backup
    from core.email import EmailUnavailable, send_failure_words

    ok = True
    reason = ""
    try:
        # The chosen service itself: the backup must not make a broken one look right.
        with email_backup.chosen_only():
            send_mail(
                f"[{short_name()}] Test email",
                "This is a test email from the portal. If you can read it, outgoing email works.",
                None,
                [request.user.email],
            )
    except EmailUnavailable as exc:
        ok = False
        reason = send_failure_words(exc.__cause__)
    record_event("system.test_email_sent", actor=request.user, request=request, metadata={"ok": ok})
    if ok:
        where = "the redirect inbox" if settings.EMAIL_REDIRECT_ALL_TO else "your email address"
        messages.success(request, f"Test email sent to {where}. Check the inbox (and spam).")
    else:
        messages.error(
            request,
            (
                f"The test email was not sent: {reason}."
                if reason
                else "The mail server refused or did not answer."
            )
            + " Check the email settings on Keys and connections (see Outgoing email below) "
            "and try again.",
        )
    if request.POST.get("next") == "server_tasks":
        return redirect("server_tasks")
    return redirect("system_status")


def _scanner_context() -> dict:
    """Malware scanning figures for System status (D39): counts only."""
    import datetime

    from django.utils.timesince import timesince

    from core.health import scanner_version
    from documents.scan_queue import waiting_files
    from documents.services import scan_summary

    if settings.DOCUMENT_SCANNER == "none":
        return {"scanner_info": None, "scan": None, "signatures_ago": "", "scan_waiting": []}
    info = scanner_version()
    ago = ""
    if info["signatures_at"]:
        # The daemon reports the database time in UTC (as the health check reads it).
        ago = timesince(info["signatures_at"].replace(tzinfo=datetime.UTC))
    return {
        "scanner_info": info,
        "scan": scan_summary(),
        "signatures_ago": ago,
        # Each waiting file in operations terms only: area, times, size,
        # attempts, last result. No names, titles, owners or addresses (D57).
        "scan_waiting": waiting_files(),
    }


def _scan_waiting(request):
    """ "Scan waiting files now": queue the scan task for each waiting file.
    Sysadmins; audited with counts only (D57)."""
    from django.contrib import messages
    from django.shortcuts import redirect

    from documents import scan_queue

    policy.require(request.user, "system.run_task")
    queued = scan_queue.queue_waiting(actor=request.user, request=request)
    if queued:
        messages.success(
            request,
            f"{queued} file{'s' if queued != 1 else ''} queued for a scan. The background worker "
            "scans them within a minute or two; refresh to see the result.",
        )
    else:
        messages.info(request, "Nothing new to queue: no waiting files, or each is already queued.")
    from core import sysadmin

    return redirect(sysadmin.url("files", "scan-queue"))


def _clear_check(request):
    """Clear a health check that remembers past failures (email, server
    errors) once the cause is fixed. Audited."""
    from django.contrib import messages
    from django.shortcuts import redirect

    from audit.services import record_event
    from core import health

    key = request.POST.get("check", "")
    if key not in health.CLEARABLE:
        messages.error(request, "That check cannot be cleared.")
        return redirect("system_status")
    health.clear(key)
    record_event(
        "system.health_check_cleared", actor=request.user, request=request, metadata={"check": key}
    )
    messages.success(request, "Cleared. The check now reflects only what happens from here on.")
    return redirect("system_status")


def _last_restart():
    """The newest Restart the portal task (D91), its agent text cleaned."""
    from core import host_tasks
    from core.server_task_views import HistoryRow

    last = host_tasks.last_restart()
    return HistoryRow(last) if last else None


def _server_errors_context() -> dict:
    """Recent server error signatures for System status (D45): class, route
    name, code location, status, release and times; never URLs or messages."""
    import datetime

    from core import errors

    since = timezone.now() - datetime.timedelta(hours=24)
    return {
        "server_errors": errors.with_words(
            errors.summary(since, order="recent", limit=SERVER_ERRORS_SHOWN)
        ),
        "server_errors_kinds": len(errors.summary(since)),
        "site_tz": site_time.name(),
    }


SERVER_ERRORS_SHOWN = 25


def _security_card() -> dict:
    """D111/D112 on System status: the level and setup mode (no owner data)."""
    from core import security_level, setup_mode

    return {
        "label": security_level.label(),
        "pending": security_level.pending_lowering(),
        "setup_mode": setup_mode.status(),
    }


@login_required
def system_status(request):
    """Operations view for sysadmins: health only, no owner data (decision D9)."""
    policy.require(request.user, "system.view_status")
    if request.method == "POST":
        from core import demo_mode

        # Install update, test email and the other actions: never while
        # demo-switched (D97; review fixes 0.45.0, BUG-002).
        demo_mode.refuse_switched(request)
    if request.method == "POST" and request.POST.get("action") == "test_email":
        return _send_test_email(request)
    if request.method == "POST" and request.POST.get("action") == "clear_check":
        return _clear_check(request)
    if request.method == "POST" and request.POST.get("action") == "scan_waiting":
        return _scan_waiting(request)
    if request.method == "POST" and request.POST.get("action") == "provider_checks":
        return _provider_checks_now(request)
    if request.method == "POST" and request.POST.get("action") == "auto_install":
        return _auto_install_action(request)
    if request.method == "POST" and request.POST.get("action") in (
        "check_updates",
        "install_update",
        "schedule_update",
        "cancel_schedule",
    ):
        # Install now / Install tonight open the release notes first (D141).
        return _update_action(request, request.POST["action"])
    # D-SYSADMIN (owner 2026-12-18): the page's parts live on System
    # administration and its area pages; this address and its buttons stay.
    from django.shortcuts import redirect

    return redirect("sysadmin_home")


def status_context(request, only=None) -> dict:
    """Everything System status showed (D9: operations data only), for the
    System administration dashboard and its area pages.

    ``only``: the names an area page shows (``core.sysadmin.AREA_STATUS``):
    only the parts that make them are gathered, so an area page doesn't run
    every health check and status read for one card (catch-up #349). None
    (the dashboard) gathers everything."""

    def want(*names) -> bool:
        return only is None or any(n in only for n in names)

    out: dict = {}
    if want("pending_migrations"):
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        out["pending_migrations"] = len(pending)
    if want("jobs", "failed_jobs"):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT status, count(*) FROM procrastinate_jobs GROUP BY status ORDER BY status"
            )
            out["jobs"] = cursor.fetchall()
            # Which kinds of job failed (task names only: never their arguments,
            # which can name people).
            cursor.execute(
                "SELECT task_name, count(*) FROM procrastinate_jobs WHERE status = 'failed' "
                "GROUP BY task_name ORDER BY count(*) DESC, task_name LIMIT 5"
            )
            out["failed_jobs"] = [(name.rsplit(".", 1)[-1], n) for name, n in cursor.fetchall()]
    if want("health", "do_first", "providers_failing"):
        health = run_checks()
        out["do_first"] = _do_first(health, request.user)
        out["providers_failing"] = sum(
            1 for r in health if r.key.startswith("provider_") and not r.ok
        )
        out["health"] = health
    parts = {
        "version": lambda: settings.APP_RELEASE,
        "nightly_hour_label": lambda: (
            f"{settings.UPDATE_NIGHTLY_HOUR % 12 or 12}:00 "
            f"{'am' if settings.UPDATE_NIGHTLY_HOUR < 12 else 'pm'}"
        ),
        "build": lambda: settings.APP_VERSION,
        "thin": policy.thinly_covered_actions,
        "security": _security_card,
        "email_redirect": lambda: bool(settings.EMAIL_REDIRECT_ALL_TO),
        "mail_hold": _mail_hold_status,
        "clearable": lambda: health_clearable,
        "update": _update_status,
        # D198: a preview running or on offer (never on the production stage).
        "release_preview": lambda: release_preview.summary(request.user),
        # D-AUTOINSTALL: test systems only (None on the production stage).
        "auto_install": lambda: auto_install.summary(request.user),
        # D-AUTO-RELEASE: the live site only (None while off and nothing is held).
        "overnight": lambda: overnight.panel(request.user),
        "can_run_task": lambda: policy.can(request.user, "system.run_task"),
        "can_view_tasks": lambda: policy.can(request.user, "system.view_tasks"),
        "last_restart": _last_restart,
        "scanner": lambda: settings.DOCUMENT_SCANNER,
        "resources": health_resources,
        "require_clean_scan": lambda: settings.DOCUMENT_REQUIRE_CLEAN_SCAN,
        "scan_stuck_minutes": lambda: SCAN_STUCK_MINUTES,
        "scan_alert_minutes": lambda: SCAN_ALERT_MINUTES,
        "key_changes": _key_changes,
        "providers": _providers,
        "incidents": lambda: _open_incidents(request.user),
        "record_chain": _record_chain_card,
        "environment": environment.summary,
        "test_copy": _test_copy_state,
        # The email usage counter's limits (0.87.0): a sysadmin sets them here.
        "can_set_email_limits": lambda: policy.can(request.user, "email.usage_limits"),
        "email_limit_rules": _email_limit_rules,
        "ai_usage": _ai_usage_card,
    }
    for name, make in parts.items():
        if want(name):
            out[name] = make()
    # Parts that make several names at once.
    if want("scanner_info", "scan", "signatures_ago", "scan_waiting"):
        out.update(_scanner_context())
    if want("server_errors", "server_errors_kinds", "site_tz"):
        out.update(_server_errors_context())
    if want("job_problems", "timeline", "growth", "email"):
        out.update(_monitoring_context())
    if want(*BROWSER_OPS_NAMES):
        out.update(_browser_ops_context(request))
    return out


def _ai_usage_card() -> dict | None:
    """D-AI-USAGE: this month's AI use by feature (counts and estimates only)."""
    from core import ai_usage

    try:
        return ai_usage.overview()
    except Exception:  # never breaks the page
        return None


def _email_limit_rules() -> dict:
    from comms import usage
    from community.rules import rule

    try:
        return {
            "daily": int(rule(usage.DAILY_RULE) or 0),
            "monthly": int(rule(usage.MONTHLY_RULE) or 0),
        }
    except Exception:  # never breaks the page
        return {"daily": 0, "monthly": 0}


@login_required
def email_limits(request):
    """The email usage counter's daily and monthly limits (0.87.0): a board
    member or a sysadmin, audited (comms.usage.set_limits). Never changes
    how email is sent. POST only."""
    from django.contrib import messages
    from django.http import HttpResponseNotAllowed
    from django.shortcuts import redirect

    from comms import usage

    policy.require(request.user, usage.PERMISSION)
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        usage.set_limits(
            daily=request.POST.get("daily", ""),
            monthly=request.POST.get("monthly", ""),
            actor=request.user,
            request=request,
        )
    except usage.UsageError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Email limits saved.")
    if policy.can(request.user, "system.view_status"):
        from core import sysadmin

        return redirect(sysadmin.url("usage", "email"))
    return redirect("community_settings")


def _mail_hold_status() -> dict:
    """The pre-launch message hold (D173) for System status: counts only."""
    from comms import mailhold

    try:
        return mailhold.status()
    except Exception:  # never breaks the page
        return {}


# WD-BOARD-027 (0.68.0): where on System status each failing check is
# explained (an in-page section); anything else points at Health checks.
_CHECK_SECTION = {
    "errors": "server-errors",
    "jobs": "jobs",
    "email": "email",
    "email_delivery": "email",
    "email_usage": "email",
    "ai_usage": "ai",
    "bounce_mailbox": "email",
    "dr_test": "dr-test",
    "record_chain": "record-chain",
    "disk": "growth",
    "storage_growth": "growth",
    "connections": "growth",
    "scan_queue": "scan-queue",
    "signatures": "scan-queue",
    "reboot_required": "health",
    # D-TUNNEL-GUARD: the Tunnel connector card on Updates and restarts.
    "tunnel_software": "tunnel-connector",
    "server_updates": "server-updates",
}

# Checks whose fix is on another page (owner 2026-12-04): the item opens that
# page, when the viewer may see it, instead of scrolling to Health checks.
_CHECK_PAGE = {
    "payments": ("online_payments", "#stripe-differences", "finance.view"),
}


def _do_first(health, user=None) -> list[dict]:
    """ "Do these first" on System status: the failing health checks, in the
    checks' own order, each with the section that explains it, or the page
    where it is fixed when that is elsewhere and the viewer may open it."""
    from django.urls import reverse

    from core.provider_checks import HEALTH_PREFIX

    out = []
    for r in health:
        if r.ok:
            continue
        section = "providers" if r.key.startswith(HEALTH_PREFIX) else _CHECK_SECTION.get(r.key)
        anchor = section or "health"
        href = f"#{anchor}"
        page = _CHECK_PAGE.get(r.key)
        if page and user is not None and policy.can(user, page[2]):
            href = reverse(page[0]) + page[1]
        out.append(
            {"key": r.key, "label": r.label, "detail": r.detail, "anchor": anchor, "href": href}
        )
    return out


def _test_copy_state():
    """The masked copy's state for the Environment card (D132): times only."""
    from core.models import TestCopyState

    return TestCopyState.objects.filter(pk=1).first()


def _providers() -> list:
    """Automated provider tests (D107): each provider's newest result and
    history strip. Operations words only."""
    from core import provider_checks

    try:
        return provider_checks.overview()
    except Exception:  # the page never fails on this panel
        return []


def _record_chain_card() -> dict | None:
    """Records integrity (D-CHAIN): the last verification and anchor, in
    operations words (table names, counts, times; never a value)."""
    try:
        from core import record_chain

        return record_chain.overview()
    except Exception:  # the page never fails on this panel
        return None


def _open_incidents(user) -> list:
    """Open incidents (D108) for the System status link."""
    try:
        from core import incidents

        return incidents.open_incidents(user)
    except Exception:  # the page never fails on this panel
        return []


def _provider_checks_now(request):
    from django.contrib import messages
    from django.shortcuts import redirect

    from core import provider_checks

    if provider_checks.request_run(actor=request.user, request=request):
        messages.success(
            request, "Provider tests queued: results appear here within a few minutes."
        )
    else:
        messages.info(
            request,
            "Provider tests were requested a moment ago or are already waiting: results "
            "appear here within a few minutes.",
        )
    from core import sysadmin

    return redirect(sysadmin.url("health", "providers"))


@login_required
def provider_checks_history(request):
    """Provider test history (D107): sysadmins, like System status. Newest
    first, 50 a page, a filter by provider. Operations words only."""
    from core import provider_checks

    policy.require(request.user, "system.view_status")
    provider = request.GET.get("provider") or ""
    if provider not in provider_checks.BY_KEY:
        provider = ""
    try:
        page = max(1, min(int(request.GET.get("page") or 1), 1000))
    except ValueError:
        page = 1
    rows, more = provider_checks.history(provider or None, page=page)
    labels = {p.key: p.label for p in provider_checks.PROVIDERS}
    return render(
        request,
        "core/provider_checks.html",
        {
            "rows": [(r, labels.get(r.provider, r.provider)) for r in rows],
            "provider": provider,
            "providers": [(p.key, p.label) for p in provider_checks.PROVIDERS],
            "page": page,
            "more": more,
            "keep_days": provider_checks.KEEP_DAYS,
            "site_tz": site_time.name(),
        },
    )


BROWSER_OPS_NAMES = (
    "channels",
    "kit",
    "ops_waiting",
    "reboot",
    "test_alert",
    "agent_ok",
    "livepatch",
    "dr",
)


def _browser_ops_context(request) -> dict:
    """D136: the channels to the server (a Repair link when one is missing),
    extra tunnel connectors, the recovery kit's state, open guarded requests."""
    from core import (
        browser_ops,
        credential_checks,
        dr_test,
        emergency_sheet,
        host_tasks,
        recovery_kit,
    )

    try:
        return {
            "sheet": emergency_sheet.status(ask_restored=True),
            "channels": browser_ops.server_channels(),
            "kit": recovery_kit.status(),
            "ops_waiting": list(browser_ops.pending()[:5]),
            "reboot": browser_ops.reboot_status(),
            "test_alert": host_tasks.last_test_alert(),
            "agent_ok": host_tasks.agent_ok(),
            "livepatch": credential_checks.livepatch_state(),
            "dr": dr_test.overview(),
        }
    except Exception as exc:  # a status read never breaks the page
        import logging

        logging.getLogger(__name__).warning(
            "system_status.browser_ops", extra={"exc_type": type(exc).__name__}
        )
        return {}


def _key_changes() -> dict:
    """Key changes on System status (D93; review EXP-001, 0.44.0): every
    change still waiting is listed, so it is seen in the portal whatever
    happened to its email; the rest is one line (owner, 0.52.0: the card
    was too tall). The full list is on Keys and connections."""
    from core import credentials

    def label(cs):
        service = credentials.BY_KEY.get(cs.change.service)
        return service.label if service else cs.change.service

    try:
        recent = credentials.recent_changes()
    except Exception:  # the page never fails on this panel
        return {"open": [], "recent": 0, "latest": None}
    open_ = [{"cs": cs, "label": label(cs)} for cs in recent if cs.state in credentials.OPEN_STATES]
    done = [cs for cs in recent if cs.state not in credentials.OPEN_STATES]
    latest = {"cs": done[0], "label": label(done[0])} if done else None
    return {"open": open_, "recent": len(done), "latest": latest}


def _monitoring_context() -> dict:
    """D74: job problems in words, the newest timeline lines, the 90-day
    storage trend. Operations data only; each part fails on its own."""
    from core import growth, job_health, ops_timeline

    out = {"job_problems": [], "timeline": [], "growth": None, "email": None}
    try:
        from comms import delivery

        out["email"] = delivery.overview()
    except Exception:  # shown by the Outgoing email check itself
        out["email"] = None
    try:
        out["job_problems"] = job_health.problems()
    except Exception:  # shown by the health check itself
        out["job_problems"] = []
    try:
        out["timeline"] = ops_timeline.recent()
    except Exception:
        out["timeline"] = []
    try:
        out["growth"] = growth.trend()
    except Exception:
        out["growth"] = None
    return out


@login_required
def ops_timeline(request):
    """The incident timeline (D74): sysadmins, like System status. Newest
    first, a filter by kind, 25 a page. Operations words and counts only."""
    from core import ops_timeline as timeline

    policy.require(request.user, "system.view_status")
    kind = request.GET.get("kind") or ""
    if kind not in timeline.FILTER_KEYS:
        kind = ""
    try:
        page = max(1, min(int(request.GET.get("page") or 1), 1000))
    except ValueError:
        page = 1
    rows, more = timeline.entries(kind or None, page=page)
    return render(
        request,
        "core/ops_timeline.html",
        {
            "rows": rows,
            "kind": kind,
            "filters": timeline.FILTERS,
            "page": page,
            "more": more,
            "window_days": timeline.WINDOW_DAYS,
            "site_tz": site_time.name(),
        },
    )


@login_required
def export_my_data(request):
    """'Download my data' (JSON). Only the signed-in person's own records."""
    import json

    from django.http import HttpResponse

    from audit.services import record_event
    from core.exports import export_for

    record_event("export.own_data", request=request, actor=request.user)
    response = HttpResponse(
        json.dumps(export_for(request.user), indent=2, default=str), content_type="application/json"
    )
    response["Content-Disposition"] = 'attachment; filename="my-portal-data.json"'
    response["Cache-Control"] = "no-store"
    return response


@login_required
def feature_settings(request):
    """Board: switch optional features on and off."""
    from django.contrib import messages
    from django.shortcuts import redirect

    from core import features

    policy.require(request.user, "features.manage")
    if request.method == "POST":
        key = request.POST.get("feature", "")
        if key not in features.BY_KEY:
            messages.error(request, "Unknown feature.")
        elif key in features.SECURITY_FEATURES:
            # EXP-004: sign-in features are switched on their setup step, which
            # asks for a fresh check and shows who would need a recovery.
            messages.info(request, "Switch this on the People and access step.")
            return redirect("setup_step", step="people")
        else:
            on = request.POST.get("enabled") == "on"
            if on and features.needs_fresh_to_turn_on(key, request):
                # Its two-person rule asks for a fresh check first (SIR-502).
                from core import fresh_mfa

                messages.info(request, str(features.FreshCheckNeeded()))
                return fresh_mfa.resume_prompt(request, reverse("setup_step", args=["features"]))
            try:
                proposal = features.set_feature(key, on, actor=request.user, request=request)
            except features.FreshCheckNeeded as exc:  # it went stale just now (#456)
                from core import fresh_mfa

                messages.info(request, str(exc))
                return fresh_mfa.resume_prompt(request, reverse("setup_step", args=["features"]))
            label = features.BY_KEY[key].label
            if proposal is not None:  # review BUG-005: a second board member agrees first
                messages.info(
                    request,
                    f"{label} goes on once another board member agrees (it is in their My items).",
                )
            else:
                messages.success(request, f"{label} switched {'on' if on else 'off'}.")
        return redirect("feature_settings")
    # One Features page (WT-038): the Community setup step, with every
    # feature's description and the switch-off warnings. This address (and a
    # single switch posted to it, above) keeps working.
    return redirect("setup_step", step="features")


def _feature_open_items() -> dict[str, tuple[int, str, str]]:
    """Open records each feature would hide, for the switch-off warning
    (counts only; cheap queries)."""
    from django.db.models import Q

    from accounts.phone_signin import count_users
    from compliance.models import Violation
    from core.scoping import system_access
    from governance.models import Election, RecordsRequest, Vote
    from operations.models import ProfileStatus, VendorProfile, WorkOrder
    from operations.onboarding_models import OPEN_ROUND_STATES

    with system_access("feature switch-off warning (counts only)"):
        return {
            # EXP-004: who signs in with codes by phone needs another way in.
            "phone_signin": (
                count_users(),
                "person signs in with codes by phone and will need a passkey, an "
                "authenticator app or a recovery to sign in",
                "people sign in with codes by phone and will need a passkey, an "
                "authenticator app or a recovery to sign in",
            ),
            "votes": (
                Vote.objects.filter(status="open").count(),
                "vote is open",
                "votes are open",
            ),
            "elections": (
                Election.objects.exclude(state="certified").count(),
                "election is under way",
                "elections are under way",
            ),
            "violations": (
                Violation.objects.exclude(state__in=["cured", "dismissed", "closed"]).count(),
                "violation is open",
                "violations are open",
            ),
            # Unapproved vendors can't be paid, and nobody can approve them while it is off.
            "vendor_onboarding": (
                VendorProfile.objects.filter(approved_at__isnull=True)
                .filter(
                    ~Q(status=ProfileStatus.DECLINED)
                    | Q(vendor__onboarding_rounds__status__in=OPEN_ROUND_STATES)
                )
                .distinct()
                .count(),
                "vendor is not approved yet and can't be approved or paid until it is on again",
                "vendors are not approved yet and can't be approved or paid until it is on again",
            ),
            "work_orders": (
                WorkOrder.objects.exclude(state__in=["completed", "closed", "cancelled"]).count(),
                "work order is open",
                "work orders are open",
            ),
            "records_requests": (
                RecordsRequest.objects.exclude(state__in=["fulfilled", "denied", "closed"]).count(),
                "records request is open",
                "records requests are open",
            ),
        }


def _switch_off_warning(feature, open_item) -> str:
    """What disappears when a feature is switched off, named for the board."""
    text = (
        f"Switch off {feature.label}? It is hidden from the menu for everyone, owners included, "
        "and its pages stop opening."
    )
    if open_item and open_item[0]:
        count, one, many = open_item
        text += f" {count} {one if count == 1 else many}."
    return text + " Its records are kept and come back if you switch it on again."


@login_required
def subject_timeline(request, pk, kind):
    """The unified history of one subject (D110), filtered to what the
    viewer may see (core/subject_timeline.py). Viewing is not audited (like
    the subject's own page); a filter by source."""
    from core import subject_timeline as st

    timeline = st.for_subject(kind, pk, request.user)
    source = request.GET.get("source") or ""
    rows = timeline.entries
    if source in st.SOURCES:
        rows = [e for e in rows if e.source == source]
    else:
        source = ""
    from core.lists import paginate

    page = paginate(request, rows, per_page=50)
    return render(
        request,
        "core/subject_timeline.html",
        {
            "timeline": timeline,
            "page": page,
            "rows": page.object_list,
            "source": source,
            "sources": [(k, v) for k, v in st.SOURCES.items() if timeline.staff or k != "activity"],
        },
    )
