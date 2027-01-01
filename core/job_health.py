"""Background jobs that failed, keep retrying, hang or wait too long (D74).

Read from Procrastinate's own tables (``procrastinate_jobs`` and
``procrastinate_events``). Only the task's name is ever read or shown,
never its arguments, which can hold ids or tokens. Each problem is said in
plain words first (what the job does, what it means, what to do), like
``core/error_words.py``, with the task name underneath for the maintainer.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import connection
from django.utils import timezone

from core.failed_work_kinds import JOBS

FAILED_HOURS = 24
RETRY_LIMIT = 3  # more attempts than this is "retried repeatedly"
STUCK_MINUTES = 45  # a job "doing" longer than this has hung
# Jobs that may well take longer: a long scan is read page by page (community.scantext).
LONG_MINUTES = {"read_scanned_document": 480}
# The worker frees a hung job by itself (core.worker_watch) in this time; only then is it said.
FREED_WITHIN = 15
WORKER_GONE = datetime.timedelta(minutes=5)  # no heartbeat of the worker's process
# The event that marks a job ended because its worker was gone (failed_work.release_cut_off):
# a restart, not a fault of the job. Nothing else here asks for a job to be aborted.
CUT_OFF_EVENT = "abort_requested"
BACKLOG_MINUTES = 20  # the oldest job due this long ago has not started
# System status "Clear" (core.health.clear): failures before this are known.
CLEARED_BEAT = "jobs_cleared"

# Task name (last part) -> what it does, in words people know.
WORDS = {
    "worker_heartbeat": "The background worker's pulse",
    "health_alerts": "The health checks and alert emails",
    "restart_when_needed": "Restarting in the restart window when it is needed",
    "purge_server_errors": "Removing old server error counts",
    "purge_issue_records": "Removing error report entries older than a week",
    "purge_expired_cache": "Removing expired sign-in limit and lockout counts",
    "expire_update_logs": "Clearing update logs fetched more than a week ago",
    "purge_expired_ips": "Removing expired IP addresses from the audit log",
    "remove_old_jobs": "Removing old finished background jobs",
    "record_background_runs": "Copying finished background jobs into the activity log",
    "summarise_background_day": "Counting yesterday's scheduled background jobs",
    "reconcile_sends": "Checking every send against the email, mail and payment services",
    "growth_snapshot": "The daily storage and database size record",
    "poll_bounces": "Reading bounced email from the bounce mailbox",
    "poll_open_checkouts": "Checking online payments with Stripe",
    "control_checkin": "Telling the provider's control portal the version and counts",
    "daily_sync": "The daily Stripe check (refunds, payouts, reconciliation)",
    "autopay": "Automatic payments",
    "bank_feed_sync": "The bank feed",
    "send_statement_emails": "Monthly statement emails",
    "send_statements_after_restore": "Monthly statements after a restore",
    "background_run": "Work started from a page (notices, statements, a package)",
    "background_resume": "Picking up page work a worker restart left behind",
    "monthly_assessments": "Posting the monthly assessment",
    "monthly_assessments_check": "The check that the monthly assessment was posted",
    "late_fees": "Late fees",
    "own_era_check": "Keeping charges from before an ownership off the owner's account",
    "bounced_notice_on_paper": "Letters for owner notices whose email bounced",
    "statements_again": "Statement emails that were refused, sent again",
    "courtesy_reminders": "Courtesy payment reminders",
    "dues_reminder_texts": "Payment reminder texts",
    "send_texts": "Payment reminders and payment texts",
    "texts_sweep": "Texts that waited for the morning",
    "answer_texts": "The helper answering texts",
    "answer_texts_again": "The helper answering texts, again within seconds",
    "weekly_digest": "Weekly summary emails",
    "board_digest_daily": "The daily board digest",
    "board_digest_weekly": "The weekly board digest",
    "inbox_digest_daily": "The daily Inbox email to the board",
    "event_reminders": "Event reminder emails",
    "tell_event_changed": "The email with an event's new time or place",
    "send_violation_email": "The email about a violation hearing or decision",
    "owner_comm_reminders": "Reminders to the board to mail owner notices' paper letters",
    "email_announcement": "Announcement emails",
    "notify_board": "Emails to the board",
    "send_invitation": "An invitation email",
    "send_recovery_link": "An account recovery email",
    "record_setup_link_request": "A request for a new setup link",
    "send_push": "Phone and browser notifications",
    "send_urgent_sms": "Urgent text messages",
    "scan_file": "Malware scanning of an upload",
    "scan_sweep": "Retrying malware scans of waiting files",
    "register_import_files": "Removing old register and home neighbors import files",
    "assistant_purge": "Deleting the help assistant's old questions",
    "helper_weather": "Reading the weather for the dashboard and the helper's welcome",
    "assistant_learn_synonyms": "The help assistant learning words from unanswered questions",
    "read_signed_form": "Reading a scanned acknowledgment form",
    "read_governing_documents": "Reading the governing documents for the Setup guide",
    "arc_deemed_approvals": "Architectural review deadlines",
    "compliance_reminders": "Recurring deadline reminders",
    "send_volunteer_replaced": "Telling a volunteer that someone else has their turn",
    "automations_start": "Turning on the automations that are on from the start",
    "volunteer_reminders": "Volunteer turn reminders and gap alerts",
    "inspection_reminders": "Inspection reminders",
    "rain_watch": "Rain watch (after-storm inspections)",
    "vendor_disposals": "Removing disposed vendor documents from the file store",
    "contact_retention": "Clearing contact details of people who left",
    "login_background_renditions": "Making smaller copies of the sign-in background",
    "prune_presence": "Forgetting who was using the portal",
    "prune_site_use": "Deleting old site use counts and search words",
    "flush_secret_choices": "Recording secret ballots",  # nosec B105 (a task name)
    "sweep_secret_choices": "Recording secret ballots (hourly sweep)",  # nosec B105
    "close_due_votes": "Closing votes at their deadline",
    "vote_deadline_reminders": "Voting deadline reminders",
    "after_commit_sends": (
        "Retrying voting notices, statement letters, board notices and account recovery "
        "alerts a send missed"
    ),
    "usps_tracking": "Reading USPS mail scans",
    "rewrap_credentials": "Giving the web server its copies of the saved keys it needs",
    "test_saved_credentials": "Testing a saved key only the background worker opens",
    "offsite_lock_on": "Turning on the off-site bucket's object lock",
    "bank_feed_run": "A bank feed refresh or sync asked for on the bank pages",
    "seal_pro_token": "Handing the Ubuntu Pro token to the server",
    "record_chain_seal": "Sealing new records into the records integrity chain",
    "record_chain_nightly": "The nightly records integrity check and its off-site anchor",
    "added_documents_purge": "Removing papers added but never filed",
    "anomaly_checks": "The daily check for unusual entries in the books",
    "apply_delayed_actions": "Carrying out approved changes once their wait is over",
    "arc_approval_reminders": "Reminders about approved home requests",
    "backup_schedule": "Starting the scheduled backup",
    "board_agenda": "Written consent deadlines and the board agenda",
    "books_auto_close": "Coding bank lines and closing finished months",
    "build_audit_export": "An audit export",
    "check_in": "Starting the review of new home requests",
    "collection_notices": "Collection reminders and notices",
    "delete_photo_file": "Removing a deleted profile photo",
    "dr_test_schedule": "Starting the quarterly recovery test",
    "draft_next_budget": "The draft of next year's budget",
    "draw_signing_page": "Drawing a page to sign",
    "email_committee_announcement": "A committee's announcement emails",
    "email_presidents_letter": "The Annual Board Letter's emails",
    "emergency_sheet_reminder": "Emergency sheet reminders",
    "esign_daily": "Signature reminders",
    "failed_work_sweep": "Picking up and reporting failed work",
    "file_month_statements": "Filing a closed month's financial statements",
    "gemini_check": "Testing the AI service",
    "host_task_results": "Emails with the results of server tasks",
    "inbox_daily": "The Inbox's daily check",
    "learned_rules": "The monthly list of new bank line rules",
    "login_suspension_upkeep": "Ending emergency suspensions on time",
    "mail_statements": "Paper statements",
    "overdue_interest": "Interest on past-due balances",
    "owner_notices": "Standard notices to owners",
    "invitation_last_days": "Reminders before an invitation ends",
    "connector_reminders": "Reminders to renew a Claude connection",
    "owner_setup_reminders": "Reminders to finish setting up",
    "payment_plans": "The daily check of payment plans",
    "poll_email_activity": "Reading which emails arrived",
    "poll_inbox": "Reading the association's inbox",
    "poll_print_mail": "Reading what happened to mailed letters",
    "rebuild_private_packet": "Building a packet again after an item was made private",
    "prepare_meetings": "Preparing the next board meeting's papers",
    "provider_checks": "Testing the outside services",
    "read_inbox_documents": "Reading papers that arrived by email",
    "read_scanned_document": "Reading a scanned document's text",
    "read_service_bills": "Reading what the outside services cost",
    "read_vendor_certificate": "Reading a vendor's certificate",
    "records_retention_scan": "The list of records past their keeping period",
    "reencrypt_vendor_documents": "Moving vendor documents to the new key",
    "refresh_assistant_library": "Teaching the help assistant a new document",
    "release_held_mail": "Sending held messages the board released",
    "renewal_reminders": "Renewal reminders",
    "rescan_vendor_file": "Scanning a vendor's file again",
    "reserve_year_end": "The reserve's year-end figures",
    "resolution_summary": "The summary of new resolutions to owners",
    "resume_held_mail": "Sending on released messages after a restart",
    "resume_print_mail_sends": "Sending on letters after a restart",
    "rollout_board_nudge": "The weekly count of open invitations",
    "run_paused_job": "A job started by hand on the test portal",
    "scan_text_sweep": "Reading the text of scanned documents",
    "send_arc_appeal_email": "The email about an owner's appeal",
    "send_arc_review_email": "The email that a home request waits for a vote",
    "send_arc_deemed_email": "The email about a home request approved by the deadline",
    "send_arc_decision_email": "The email with a home request's decision",
    "send_print_mail": "Sending a letter through the mail service",
    "send_queued_transfer_invitations": "Inviting the new owners of a sold home",
    "send_method_notice": "The email that a sign-in method was added",
    "send_signup_notice": "The email that an account was activated",
    "send_vendor_onboarding_link": "The email with a vendor's form",
    "server_sample": "The hourly memory reading",
    "signoff_deadlines": "Neighbors' reminders and deadlines on home requests",
    "special_assessments": "Charging special assessment installments",
    "test_copy_keys": "Keeping the test portal's copy up to date",
    "vendor_reminders": "Asking vendors for missing papers",
    "withhold_vote_records": "Closing a vote's records to a board member left out",
}


def short_name(task_name: str) -> str:
    return (task_name or "").rsplit(".", 1)[-1][:80]


def what(task_name: str) -> str:
    name = short_name(task_name)
    return WORDS.get(name, f"A background job ({name})")


@dataclass
class Problem:
    kind: str  # failed / retried / stuck / backlog
    task: str  # short task name
    count: int
    minutes: int = 0

    @property
    def plain(self) -> str:
        subject = what(self.task)
        n = self.count
        if self.kind == "failed":
            return (
                f"{subject} failed {n} time{'s' if n != 1 else ''} in the last day. "
                "Whatever it does did not happen; it runs again at its next time. "
                "If it keeps failing, tell the portal's maintainer (the web and worker logs "
                "have the error type)."
            )
        if self.kind == "retried":
            return (
                f"{subject} has been tried {n} times and has not succeeded yet. "
                "It will be tried again; if it keeps failing, tell the portal's maintainer."
            )
        if self.kind == "stuck":
            return (
                f"{subject} started {self.minutes} minutes ago and has not finished. "
                "The portal could not free it by itself: restart the portal on Server tasks. "
                "If it happens again, tell the portal's maintainer."
            )
        return (
            f"{n} background job{'s' if n != 1 else ''} waiting, the oldest for "
            f"{self.minutes} minutes ({subject}). The worker is not keeping up or is not "
            "running: check Background worker above."
        )


def limit_minutes(name: str) -> int:
    """How long the job ``name`` may run before it counts as hung."""
    return LONG_MINUTES.get(name, STUCK_MINUTES)


def is_hung(name: str, minutes: int) -> bool:
    return minutes > limit_minutes(name)


def running(now=None, *, silent_too: bool = False) -> list[tuple[str, int]]:
    """(job, minutes it has run) of each job a live worker runs now, the longest first. One
    whose worker is gone runs no more: ``failed_work`` frees it within minutes. ``silent_too``:
    also those whose worker gives no heartbeat (the worker's own watch, core.worker_watch)."""
    now = now or timezone.now()
    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.task_name, max(e.at) FROM procrastinate_jobs j "
            "JOIN procrastinate_workers w ON w.id = j.worker_id "
            "AND (%s OR w.last_heartbeat >= %s) "
            "JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'started' "
            "WHERE j.status = 'doing' GROUP BY j.id, j.task_name ORDER BY max(e.at)",
            [silent_too, now - WORKER_GONE],
        )
        return [
            (short_name(task), max(0, int((now - at).total_seconds() // 60)))
            for task, at in cur.fetchall()
        ]


def _cleared_at():
    from core.models import Heartbeat

    beat = Heartbeat.objects.filter(name=CLEARED_BEAT).first()
    return beat.at if beat else None


def _pressed() -> set[str]:
    """Jobs on Failed work that a person ran again and that still need someone."""
    from core.models import FailedWork

    rows = FailedWork.objects.filter(
        source=FailedWork.Source.JOB, state=FailedWork.State.OPEN, pressed_at__isnull=False
    )
    return set(rows.values_list("name", flat=True))


def problems(now=None) -> list[Problem]:
    now = now or timezone.now()
    since = now - datetime.timedelta(hours=FAILED_HOURS)
    cleared = _cleared_at()
    if cleared and cleared > since:
        since = cleared
    out: list[Problem] = []
    with connection.cursor() as cur:
        cur.execute(
            "SELECT j.task_name, count(DISTINCT j.id) FROM procrastinate_jobs j "
            "JOIN procrastinate_events e ON e.job_id = j.id "
            "WHERE j.status = 'failed' AND e.type = 'failed' AND e.at >= %s "
            # Cut off by a restart: Failed work runs it again, and tells the board if it can't.
            "AND NOT EXISTS (SELECT 1 FROM procrastinate_events c "
            "WHERE c.job_id = j.id AND c.type = %s) "
            "GROUP BY j.task_name ORDER BY count(DISTINCT j.id) DESC, j.task_name LIMIT 10",
            [since, CUT_OFF_EVENT],
        )
        failed = [(short_name(t), n) for t, n in cur.fetchall()]
        # Waiting for a person is no fault; failing after they pressed is.
        waits = {name for name, _n in failed if name in JOBS and JOBS[name].asks}
        if waits:
            waits -= _pressed()
        out += [Problem("failed", name, n) for name, n in failed if name not in waits]
        cur.execute(
            "SELECT task_name, max(attempts) FROM procrastinate_jobs "
            "WHERE status IN ('todo', 'doing') AND attempts > %s "
            "GROUP BY task_name ORDER BY max(attempts) DESC, task_name LIMIT 10",
            [RETRY_LIMIT],
        )
        out += [Problem("retried", short_name(t), n) for t, n in cur.fetchall()]
        out += [
            Problem("stuck", name, 1, minutes)
            for name, minutes in running(now)
            if is_hung(name, minutes - FREED_WITHIN)
        ]
        cur.execute(
            "SELECT count(*), min(coalesce(j.scheduled_at, e.at)), "
            "(array_agg(j.task_name ORDER BY coalesce(j.scheduled_at, e.at)))[1] "
            "FROM procrastinate_jobs j "
            "LEFT JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'deferred' "
            "WHERE j.status = 'todo' AND (j.scheduled_at IS NULL OR j.scheduled_at <= %s)",
            [now],
        )
        waiting, oldest, task = cur.fetchone()
        if waiting and oldest is not None:
            minutes = int((now - oldest).total_seconds() // 60)
            if minutes > BACKLOG_MINUTES:
                out.append(Problem("backlog", short_name(task or ""), waiting, minutes))
    return out


def check():
    """For core.health: (ok, detail)."""
    found = problems()
    if not found:
        return True, "No failed, hanging or waiting jobs"
    first = found[0]
    more = len(found) - 1
    detail = first.plain
    if more:
        detail += f" (and {more} more problem{'s' if more != 1 else ''}: see System administration)"
    return False, detail


def alert_lines(limit: int = 5) -> list[str]:
    """For the alert email: each problem in words, the task name under it."""
    lines = []
    try:
        found = problems()
    except Exception as exc:  # the alert itself must still go out
        return [f"  (job list unavailable: {type(exc).__name__})"]
    for p in found[:limit]:
        lines.append(f"  • {p.plain}")
        lines.append(f"      Technical: task {p.task}, {p.kind}")
    return lines


def clear(now=None) -> None:
    """Forget failures seen so far (System status "Clear"; the caller audits)."""
    from core.models import Heartbeat

    Heartbeat.objects.update_or_create(name=CLEARED_BEAT, defaults={"at": now or timezone.now()})
