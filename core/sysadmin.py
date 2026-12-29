"""System administration (D-SYSADMIN, owner 2026-12-18): one dashboard and
its area pages in place of System status, Server tasks, Incidents and Error
reports in the menu ("these pages are very long and the difference between
them isn't clear"; the owner chose to fold all four).

Presentation only: every area keeps the permission its content had (the
health figures ``system.view_status``, sysadmins; the backups, update, task
list and history ``system.view_tasks``, which the board also holds, read
only), and every button posts to the view that handled it before, which
checks its own permission again (``system.run_task`` to start a task).

Each server task belongs to exactly one area (``AREAS``; a guard test checks
every kind the portal offers is placed once).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.urls import reverse

from core import policy


@dataclass(frozen=True)
class Area:
    slug: str
    title: str
    # Who opens the page: the widest permission any of its parts needs.
    permission: str
    blurb: str
    # The server tasks offered on this page, in this order.
    kinds: tuple[str, ...] = ()
    # The "Send a test email" row (a System status action, not a host task).
    test_email: bool = False
    # A page of its own elsewhere (Incidents): the card links there.
    url_name: str = ""
    sections: tuple[str, ...] = field(default=())


AREAS: tuple[Area, ...] = (
    Area(
        "health",
        "Health checks",
        "system.view_status",
        "Every check, the outside providers and records integrity.",
        kinds=("health_check", "test_alert", "restart_record_chain"),
        test_email=True,
    ),
    Area(
        "backups",
        "Backups and recovery",
        "system.view_tasks",
        "Back up, restore, drills, the recovery kit, the schedule and the emergency sheet.",
        kinds=(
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
    Area(
        "updates",
        "Updates and restarts",
        "system.view_tasks",
        "Install a release, try a preview, restart and repair; the server's software.",
        kinds=(
            "install_preview",
            "update_log",
            "restart_app",
            "reboot_server",
            "repair_agent",
            "repair_health_timer",
        ),
    ),
    Area(
        "jobs",
        "Scheduled jobs and restarts",
        "system.view_tasks",
        "Every scheduled job and its time, and the restart window.",
        url_name="scheduled_jobs",
    ),
    Area(
        "host",
        "Host security",
        "system.view_status",
        "Firewall, live patching, intrusion monitoring and alerts.",
        kinds=("harden_host", "livepatch_on", "livepatch_off"),
    ),
    Area(
        "secrets",
        "Server secrets",
        "system.view_tasks",
        "The Django key, database passwords, the key-encryption key and the tunnel.",
        kinds=(
            "rotate_secret_key",
            "rotate_db_password",
            "rotate_kek",
            "restore_secret_key",
            "replace_tunnel_token",
            "tunnel_orphans",
        ),
    ),
    Area(
        "files",
        "Files and storage",
        "system.view_status",
        "The file store, malware scanning, disk, memory and database growth.",
        kinds=("files_to_r2", "files_to_local", "files_remove_local", "free_disk"),
    ),
    Area(
        "usage",
        "Email and AI usage",
        "system.view_status",
        "Email sent against the limits, delivery reports and AI spend.",
    ),
    Area(
        "costs",
        "Outside service costs",
        "system.service_costs",
        "What Twilio, Amazon, Cloudflare and the other services cost, by month.",
        url_name="service_costs",
    ),
    Area(
        "errors",
        "Errors and jobs",
        "system.view_status",
        "Server errors, background job problems and Error reports.",
    ),
    Area(
        "incidents",
        "Incidents",
        "system.run_task",
        "Declare one, follow it to its review, and the timeline.",
        url_name="incidents",
    ),
    Area(
        "testing",
        "Test site and demo",
        "system.view_tasks",
        "This site, the test box, testers, demo data and going live.",
        kinds=("reseed_demo", "send_test_copy", "refresh_test_copy", "make_production"),
    ),
    Area(
        "access",
        "Access",
        "system.view_status",
        "Security level, setup mode, suspended logins and invitations.",
    ),
    Area(
        "helper",
        "Helper insights",
        "system.helper_insights",
        "Which helper people use, what they ask, how well it answers and what it costs.",
        url_name="helper_insights",
    ),
    Area(
        "signins",
        "Sign-in insights",
        "system.signin_insights",
        "Failed sign-ins: friction or an attack, and who still has a password.",
        url_name="signin_insights",
    ),
    Area(
        "connector",
        "Claude connections",
        "system.connector_review",
        "Who has Claude connected, how much it is used, and ending a connection.",
        url_name="connector_admin",
    ),
    Area(
        "history",
        "Task history",
        "system.view_tasks",
        "Every server task: who asked, when, and what it reported.",
    ),
)

BY_SLUG = {a.slug: a for a in AREAS}

# Where each section of the old System status lives now (its anchor id).
SECTION_AREA = {
    "health": "health",
    "providers": "health",
    "record-chain": "health",
    "dr-test": "backups",
    "backups": "backups",
    "email": "usage",
    "ai": "usage",
    "server-errors": "errors",
    "jobs": "errors",
    "growth": "files",
    "scan-queue": "files",
    "security": "access",
    "environment": "testing",
    "tunnel-connector": "updates",
    "server-updates": "updates",
}


# The System status names each area page shows (catch-up #349): an area page
# gathers only these (``core.views.status_context(only=...)``), not every
# health check and status read. Kept in step with the templates by
# core/tests/test_sysadmin_area_status.py. An area not listed gathers everything.
AREA_STATUS: dict[str, frozenset[str]] = {
    "health": frozenset(
        {"can_run_task", "clearable", "do_first", "health", "providers"}
        | {"providers_failing", "record_chain"}
    ),
    "backups": frozenset({"can_run_task", "dr"}),
    "updates": frozenset(
        {"auto_install", "build", "can_run_task", "last_restart", "nightly_hour_label"}
        | {"pending_migrations", "release_preview", "update", "version"}
    ),
    "host": frozenset({"agent_ok", "can_run_task", "test_alert", "update"}),
    "files": frozenset(
        {"can_run_task", "growth", "require_clean_scan", "resources", "scan"}
        | {"scan_alert_minutes", "scan_stuck_minutes", "scan_waiting", "scanner"}
        | {"scanner_info", "signatures_ago"}
    ),
    "usage": frozenset(
        {"ai_usage", "can_set_email_limits", "email", "email_limit_rules", "email_redirect"}
        | {"mail_hold", "site_tz"}
    ),
    "errors": frozenset(
        {"failed_jobs", "incidents", "job_problems", "jobs", "server_errors"}
        | {"server_errors_kinds", "site_tz", "timeline"}
    ),
    "testing": frozenset({"environment", "test_copy"}),
    "access": frozenset({"key_changes", "security", "thin"}),
    "secrets": frozenset(),
    "history": frozenset(),
}


def area_for_kind(kind: str) -> Area | None:
    for a in AREAS:
        if kind in a.kinds:
            return a
    return None


def url(slug: str, anchor: str = "") -> str:
    area = BY_SLUG[slug]
    base = reverse(area.url_name) if area.url_name else reverse("sysadmin_area", args=[slug])
    return base + (f"#{anchor}" if anchor else "")


def home_url(user) -> str:
    """Where "System administration" opens for this person: the dashboard for
    a sysadmin (health is theirs, D9), Task history for the board, which reads
    the tasks without the health figures. Links use this rather than the old
    Server tasks address, which only redirects here (nightly walk 2026-12-20)."""
    if policy.can(user, "system.view_status"):
        return reverse("sysadmin_home")
    return url("history")


def visible(user) -> list[Area]:
    """The areas this login may open, in order."""
    from core import features

    return [
        a
        for a in AREAS
        if policy.can(user, a.permission)
        and (not a.url_name or features.url_name_enabled(a.url_name))
    ]


def tasks_for(area: Area, tasks) -> list:
    """The offered tasks that belong on ``area``, in its order."""
    by_kind = {str(t.kind): t for t in tasks}
    return [by_kind[k] for k in area.kinds if k in by_kind]


def check_href(item: dict) -> str:
    """Where a failing check on the dashboard opens: its area page at the
    section that explains it (or the page it named, e.g. Online payments)."""
    href = item.get("href") or ""
    if href and not href.startswith("#"):
        return href
    anchor = item.get("anchor") or "health"
    return url(SECTION_AREA.get(anchor, "health"), anchor)
