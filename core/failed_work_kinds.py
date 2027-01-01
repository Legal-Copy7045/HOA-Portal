"""How each thing the portal does by itself recovers when it fails (D-FAILED-WORK).

Every background job has an entry in ``JOBS`` and every kind of page run one in ``RUNS``
(``core/tests/test_failed_work_guard.py`` fails for a new one without). An entry says:

* ``effect``: what the failure means for owners and the board, in one plain sentence.
* ``mode``, how it recovers:

  - ``AGAIN``: running it once more is safe, because the job marks each charge, email or
    record it finishes and skips those the next time. The portal tries again by itself
    (``failed_work.WAITS``); after that a person gets a "Run it again" button.
  - ``NEXT``: its own next scheduled run does what this one left. Nothing is run by hand.
  - ``PAGE``: running it again blindly could repeat something people already got, or is
    pointless later. ``do`` says what to do and ``page`` where.

* ``covered``: a scheduled job that picks up whatever this one left, so this one's failure
  needs nobody (the covering job's own failure is reported), or ``THE_PAGE`` when the page
  that asked for it shows the failure and asks again.
* ``people``: it writes to people, so a late or repeated run waits for the daytime.
* ``urgent``: money, votes or legal deadlines: the board's email never waits for a digest.
* ``asks``: never run again by itself: a person looks first and presses.
* ``own``: the job tells the board itself; it is listed, never emailed or shown twice.
"""

from __future__ import annotations

from dataclasses import dataclass

AGAIN, NEXT, PAGE = "again", "next", "page"
MODES = (AGAIN, NEXT, PAGE)
THE_PAGE = "the page"


@dataclass(frozen=True)
class Work:
    mode: str
    effect: str
    do: str = ""
    page: str = ""  # a URL name without arguments
    covered: str = ""
    people: bool = False
    urgent: bool = False
    own: bool = False
    asks: bool = False


HOUSEKEEPING = "Owners don't notice this. It is upkeep the portal does behind the scenes."


def _again(effect: str = HOUSEKEEPING, page: str = "", **kw) -> Work:
    return Work(AGAIN, effect, page=page, **kw)


def _next(effect: str = HOUSEKEEPING, page: str = "", **kw) -> Work:
    return Work(NEXT, effect, page=page, **kw)


def _page(effect: str, do: str, page: str, **kw) -> Work:
    return Work(PAGE, effect, do=do, page=page, **kw)


def _covered(by: str) -> Work:
    return Work(NEXT, HOUSEKEEPING, covered=by)


JOBS: dict[str, Work] = {
    # --- Accounts ---
    "send_invitation": _again(
        "Someone invited to the portal has not received their invitation.", "rollout", people=True
    ),
    "send_signup_notice": _again(
        "An owner was not told by email that their account was activated.", "people", people=True
    ),
    "send_method_notice": _again(
        "Someone was not emailed that a passkey or authenticator app was added to their sign-in.",
        "people",
        people=True,
        urgent=True,
    ),
    "send_recovery_link": _page(
        "Someone who asked to recover their sign-in did not get the link.",
        "Nothing, unless they call: they can ask again on the sign-in help page.",
        "people",
    ),
    "record_setup_link_request": _page(
        "Someone's request for a new setup link may not have reached the board.",
        "If an owner says they can't sign in, send them a new invitation.",
        "rollout",
    ),
    "rollout_board_nudge": _next("The weekly count of open invitations was not sent.", "rollout"),
    "login_suspension_upkeep": _next(
        "An emergency suspension may last longer than its 24 hours.", "approvals", urgent=True
    ),
    "owner_setup_reminders": _again(
        "Owners who stopped partway through setup got no reminder.", people=True
    ),
    "invitation_last_days": _again(
        "Someone whose invitation ends soon got no reminder.", "rollout", people=True
    ),
    "connector_reminders": _again(
        "A board member whose Claude connection ends soon got no reminder.", people=True
    ),
    # --- Counts, logs and clean-up ---
    "prune_site_use": _again(),
    "purge_expired_ips": _again(),
    "record_background_runs": _next(),
    "summarise_background_day": _again(),
    "purge_server_errors": _again(),
    "purge_issue_records": _again(),
    "purge_expired_cache": _again(),
    "expire_update_logs": _next(),
    "remove_old_jobs": _again(),
    "growth_snapshot": _again(),
    "server_sample": _next(),
    "prune_presence": _next(),
    "rewrap_credentials": _next(),
    "reencrypt_vendor_documents": _again(
        "Some vendor documents are still stored under the old key. They stay readable while "
        "that key is kept.",
        "keys_connections",
    ),
    "added_documents_purge": _again(),
    "register_import_files": _again(),
    "contact_retention": _again(
        "Contact details of people who left are kept longer than planned.", "retention"
    ),
    "assistant_purge": _again(),
    "assistant_learn_synonyms": _again(),
    "refresh_assistant_library": _again(
        "The help assistant may not know the newest document yet.", "documents"
    ),
    "login_background_renditions": _next(),
    "delete_photo_file": _again("A removed profile photo is still in the file store."),
    "vendor_disposals": _again(
        "Vendor documents that were disposed of are still in the file store.", "vendors"
    ),
    # --- The portal's own watch ---
    "worker_heartbeat": _next("The portal can't tell whether its background work is running."),
    "health_alerts": _next("The portal can't warn anyone about problems by email."),
    "failed_work_sweep": _next("Failed work is not picked up or reported."),
    "provider_checks": _next("The outside services are not being tested.", "server_tasks"),
    "gemini_check": _next("The AI service is not being tested."),
    "host_task_results": _next("Results of server tasks are not emailed.", "server_tasks"),
    "background_resume": _next("Work started from a page may stand still after a restart."),
    "apply_delayed_actions": _next(
        "Changes the board approved, whose waiting time is over, have not taken effect.",
        "approvals",
        urgent=True,
    ),
    "emergency_sheet_reminder": _again(
        "Nobody is reminded when the printed emergency sheet is out of date.", "emergency_sheet"
    ),
    "record_chain_seal": _next("New records are not sealed against later changes yet."),
    "record_chain_nightly": _again("Last night's check that no record was altered did not run."),
    # --- Server ---
    "backup_schedule": _next("The scheduled backup may not start.", "server_tasks", urgent=True),
    "restart_when_needed": _next(
        "A restart the server or the portal needs may not start in its window.", "scheduled_jobs"
    ),
    "dr_test_schedule": _next(
        "The quarterly recovery test may not start on its day.", "server_tasks"
    ),
    "test_copy_keys": _next("The test portal's copy may not refresh."),
    "run_paused_job": _page(
        "A job started by hand on the test portal did not finish.",
        "Start it again on Server tasks.",
        "server_tasks",
    ),
    "test_saved_credentials": _page(
        "The test of a saved key gave no result.",
        "Ask a sysadmin to press Test again on Keys and connections.",
        "keys_connections",
    ),
    "offsite_lock_on": _page(
        "The off-site backups are not protected against deletion yet.",
        "Ask a sysadmin to press Turn on object lock again on Keys and connections.",
        "keys_connections",
    ),
    "seal_pro_token": _page(
        "A server task that was asked for did not start.",
        "Ask a sysadmin to start it again on Server tasks.",
        "server_tasks",
    ),
    "control_checkin": _next(
        "The provider's control portal shows older counts. Nothing here depends on it."
    ),
    "read_service_bills": _again(
        "The outside services' costs are not up to date.", "service_costs"
    ),
    # --- Work started from a page ---
    "background_run": _covered("background_resume"),
    # --- Home requests (ARC) ---
    "arc_deemed_approvals": _again(
        "Home requests past their deadline have not been closed or approved as the rules say.",
        "arc_list",
        urgent=True,
    ),
    "check_in": _next("New home requests wait for a person to start the review.", "arc_list"),
    "read_signed_form": _page(
        "A signed acknowledgment form was not read.",
        "Open the request and enter the signatures by hand, or read the form again there.",
        "arc_list",
    ),
    "signoff_deadlines": _again(
        "Neighbors were not reminded, and requests past the neighbors' deadline have not moved on.",
        "arc_list",
        people=True,
        urgent=True,
    ),
    "arc_approval_reminders": _again(
        "Owners were not reminded to acknowledge an approval or finish a project.",
        "arc_list",
        people=True,
    ),
    "send_arc_decision_email": _again(
        "An owner has not been told of the decision on their home request.",
        "arc_list",
        people=True,
        urgent=True,
    ),
    "send_arc_appeal_email": _again(
        "The board members who decide an owner's appeal were not emailed.", "arc_list", urgent=True
    ),
    "send_arc_review_email": _again(
        "The reviewers were not told that a home request waits for their vote.",
        "arc_list",
        urgent=True,
    ),
    "send_arc_deemed_email": _again(
        "The board was not told that a home request was approved by the deadline.", "arc_list"
    ),
    # --- Email, texts, paper mail ---
    # Each address that has it is kept (D-REACH), so only the others are emailed.
    "email_announcement": _again(
        "An announcement reached some people by email, but not all.",
        "announcements",
        people=True,
    ),
    "email_committee_announcement": _page(
        "A committee's announcement reached some people by email, but not all.",
        "Open the announcement and tell the others another way. Running the email again would "
        "write a second time to those who have it.",
        "announcements",
    ),
    "weekly_digest": _again("Some owners did not get their weekly summary.", people=True),
    "board_digest_daily": _again("Some board members did not get their daily digest."),
    "board_digest_weekly": _again("Some board members did not get their weekly digest."),
    "inbox_digest_daily": _next("The daily Inbox email to the board did not go.", "inbox"),
    "send_push": _page(
        "A phone notification did not go out.",
        "Nothing: the news itself is in the portal.",
        "my_items",
    ),
    "send_violation_email": _again(
        "An owner was not emailed about their violation hearing or the board's decision.",
        "violations",
        people=True,
        urgent=True,
    ),
    "tell_event_changed": _again(
        "People going to an event were not emailed its new time or place.", people=True
    ),
    "event_reminders": _next("People going to an event were not reminded.", people=True),
    "send_urgent_sms": _page(
        "An urgent text may not have reached everyone.",
        "Some people may have it already, so it is never repeated by itself. Open Urgent text "
        "and decide whether to send another.",
        "urgent_notice",
        urgent=True,
    ),
    "send_texts": _covered("texts_sweep"),
    "texts_sweep": _next("Payment and reminder texts are not going out."),
    "answer_texts": _next("Texts to the portal's helper are not being answered."),
    "answer_texts_again": _covered("answer_texts"),
    "dues_reminder_texts": _again("Owners who chose texts got no payment reminder.", people=True),
    "usps_tracking": _next("The tracking of paper mail is not up to date.", "paper_mail"),
    "poll_print_mail": _next(
        "What happened to mailed letters is not up to date.", "paper_mail", urgent=True
    ),
    "poll_bounces": _next("Emails that came back are not noticed.", urgent=True),
    "poll_inbox": _next("New email to the association is not coming in.", "inbox", urgent=True),
    "read_inbox_documents": _next(
        "Bills and requests that arrived by email are not read yet.", "inbox"
    ),
    "inbox_daily": _again("The Inbox's daily check did not run.", "inbox"),
    "poll_email_activity": _next("Emails that were refused or came back are not noticed."),
    "send_print_mail": _covered("resume_print_mail_sends"),
    "resume_print_mail_sends": _next(
        "Letters that were being sent when the portal restarted stand still.",
        "paper_mail",
        urgent=True,
    ),
    "release_held_mail": _covered("resume_held_mail"),
    "bounced_notice_on_paper": _page(
        "An owner's notice bounced and its paper copy could not be prepared.",
        "Prepare the letter from My items or the notice's page.",
        "paper_mail",
        urgent=True,
    ),
    "resume_held_mail": _next("Held messages the board released stand still.", "mail_hold"),
    "mail_statements": _next("Paper statements may go out late.", "paper_mail", urgent=True),
    "owner_notices": _again(
        "A standard notice to owners did not go out.",
        "owner_communications",
        people=True,
        urgent=True,
    ),
    "owner_comm_reminders": _again(
        "The board was not reminded of paper letters still to be mailed.", "owner_communications"
    ),
    "reconcile_sends": _again("Yesterday's messages were not checked for losses."),
    "after_commit_sends": _next(
        "Notices that missed their first try are not sent again.", urgent=True
    ),
    "notify_board": _page(
        "An email to the board about people or roles did not reach everyone.",
        "Open My items and Approvals: what the email was about is there.",
        "my_items",
    ),
    # --- Community ---
    "read_governing_documents": _page(
        "The governing documents were not read for the Setup guide.",
        "Ask for the reading again on the Setup guide.",
        "setup_home",
    ),
    "read_scanned_document": _covered("scan_text_sweep"),
    "scan_text_sweep": _next("Scanned documents can't be searched yet.", "documents"),
    "send_queued_transfer_invitations": _again(
        "New owners of a sold home have not been invited.", "rollout", people=True
    ),
    "helper_weather": _next("The weather on the dashboard is out of date."),
    # --- Documents ---
    "scan_file": _covered("scan_sweep"),
    "scan_sweep": _next("New uploads can't be opened until they are scanned.", "documents"),
    "renewal_reminders": _again("The board was not reminded of renewals.", "renewals"),
    "records_retention_scan": _again(
        "The list of records past their keeping period is not up to date.", "records_retention"
    ),
    "esign_daily": _again(
        "People asked to sign were not reminded, or a signed document was not finished.",
        "signatures",
        people=True,
        urgent=True,
    ),
    "draw_signing_page": _covered(THE_PAGE),
    # --- Meetings and votes ---
    "flush_secret_choices": _covered("sweep_secret_choices"),
    "sweep_secret_choices": _next("Secret ballots are not counted yet.", "voting", urgent=True),
    "close_due_votes": _next("Votes past their deadline are still open.", "voting", urgent=True),
    "vote_deadline_reminders": _next(
        "Owners who have not voted were not reminded.", "voting", urgent=True
    ),
    "email_presidents_letter": _page(
        "The Annual Board Letter was published, but its email did not finish.",
        "Open Board letters to see whether it went. Some owners may have it already.",
        "board_letters",
        urgent=True,
    ),
    "resolution_summary": _again(
        "Owners were not told of resolutions the board passed.", "resolutions", people=True
    ),
    "withhold_vote_records": _again(
        "A record may still be visible to a board member it was just withheld from.",
        "board_agenda",
        urgent=True,
    ),
    "prepare_meetings": _again("The next board meeting's papers are not prepared.", "board_agenda"),
    "rebuild_private_packet": _again(
        "A meeting packet may still show an item that was made private since.",
        "board_agenda",
        urgent=True,
    ),
    "board_agenda": _next(
        "Written consents past their deadline are still open, and the agenda is not up to date.",
        "board_agenda",
        urgent=True,
    ),
    # --- Money ---
    "monthly_assessments": _again(
        "This month's charge may not be on every home yet.", "ledger_home", urgent=True, own=True
    ),
    "monthly_assessments_check": _again(
        "Nobody checked that this month's charge was posted.", "ledger_home", urgent=True
    ),
    "special_assessments": _again(
        "A special assessment installment that is due was not charged.",
        "special_assessments",
        urgent=True,
    ),
    "payment_plans": _again(
        "Payment plans that were finished or broken are not marked.", "payment_plans"
    ),
    "overdue_interest": _again("Interest was not charged.", "interest"),
    "late_fees": _again("Late fees were not charged.", "collections", urgent=True),
    "collection_notices": _again(
        "Collection reminders and notices did not go out.",
        "collections",
        people=True,
        urgent=True,
    ),
    "courtesy_reminders": _again(
        "Owners with a past-due balance got no reminder.", "collections", people=True
    ),
    "send_statement_emails": _again(
        "Some owners have not received this month's statement.",
        "ledger_home",
        people=True,
        urgent=True,
    ),
    "send_statements_after_restore": _again(
        "The month's statements may have gone out before the portal was restored from a backup, "
        "so they were not sent again.",
        "ledger_home",
        do="Ask an owner whether that month's statement came, or look at the mail service's "
        "own list. If not, press Run it again: every home gets it once. If it did, press "
        "Dealt with, and prepare the paper statements on Paper mail if they are not there.",
        people=True,
        urgent=True,
        asks=True,
    ),
    "statements_again": _next(
        "Statement emails that were refused are not being sent again.", "sends", urgent=True
    ),
    "autopay": _next(
        "Automatic payments are not being taken or followed.", "online_payments", urgent=True
    ),
    "poll_open_checkouts": _next(
        "Online payments may not show on owners' accounts yet.", "online_payments", urgent=True
    ),
    "daily_sync": _again(
        "Refunds, returned payments and payouts are not up to date.",
        "online_payments",
        urgent=True,
    ),
    "bank_feed_sync": _again("New bank lines did not come in today.", "bank_feed"),
    "bank_feed_run": _page(
        "A bank feed refresh did not finish.", "Press Sync now again.", "bank_feed"
    ),
    "books_auto_close": _again(
        "Bank lines were not coded, and a month ready to close is still open.", "bank_feed"
    ),
    "file_month_statements": _again(
        "A closed month's financial statements are not in Documents yet.", "documents"
    ),
    "build_audit_export": _page(
        "An audit export was not built.", "Ask for the export again.", "audit_exports"
    ),
    "anomaly_checks": _again("The daily check for unusual entries did not run.", "anomalies"),
    "learned_rules": _again("The monthly list of new bank line rules was not sent.", "bank_feed"),
    "draft_next_budget": _again("Next year's budget was not drafted.", "budgets"),
    "own_era_check": _again(
        "An owner's account may still show something from before they owned the home.",
        "ledger_home",
    ),
    "reserve_year_end": _again("The reserve's year-end figures were not recorded.", "reserve_plan"),
    # --- Property and vendors ---
    "compliance_reminders": _again(
        "The board was not reminded of a coming deadline.", "compliance", urgent=True
    ),
    "volunteer_reminders": _again("Volunteers were not reminded of their turn.", people=True),
    "send_volunteer_replaced": _again(
        "A volunteer was not told that someone else has their turn.", people=True
    ),
    "inspection_reminders": _again("Nobody was reminded of an inspection.", "inspections"),
    "rain_watch": _again(
        "The rain was not checked, so an after-storm inspection may be missing.", "inspections"
    ),
    "send_vendor_onboarding_link": _again(
        "A vendor did not get the link to the form.", "vendors", people=True
    ),
    "automations_start": _next(
        "Automations that are on from the start wait to be turned on.", "automations"
    ),
    "vendor_reminders": _again(
        "Vendors were not asked for missing papers.", "vendors", people=True
    ),
    "read_vendor_certificate": _again("A vendor's certificate was not read.", "vendors"),
    "rescan_vendor_file": _again("A vendor's file can't be opened until scanned.", "vendors"),
}

# Work a person started from a page (core/background.py, by kind). ``urgent`` here also means
# the board is emailed; otherwise only the person who pressed the button finds it in My items.
RUNS: dict[str, Work] = {
    "comms.owner_communication": _again(
        "An owner notice the board approved has not reached everyone by email.",
        "owner_communications",
        people=True,
        urgent=True,
    ),
    "comms.inbox_documents": _again("The email's documents were not read.", "inbox"),
    "core.bulk_email": _page(
        "Some of the reminders were not sent.",
        "Send them again from the same page. Whoever was reminded already is skipped.",
        "my_items",
    ),
    "documents.added_read": _again("The document was not sorted.", "documents"),
    # A second try by itself could write over what was typed since.
    "governance.letter_draft": _page(
        "The letter was not drafted.",
        "Open the letter and ask for the draft again.",
        "board_letters",
    ),
    "ledger.opening_statements": _again(
        "Some owners have not received their opening statement.",
        "ledger_home",
        people=True,
        urgent=True,
    ),
    "ledger.bank_statement_read": _again("The bank statement was not read.", "bank_feed"),
    "ledger.year_end_package": _page(
        "The year-end package was not built.", "Ask for the package again.", "ledger_home"
    ),
}

# Health checks (core.health.CHECKS) that watch something the board relies on: failing this
# many hours, the board is told. Title, hours, work.
CHECKS: dict[str, tuple[str, int, Work]] = {
    "worker": (
        "The portal's background work has stopped",
        0,
        _page(
            "Nothing the portal does by itself is happening: no charges, automatic payments, "
            "emails or reminders. Nothing is lost; it catches up once it runs again.",
            "Ask a sysadmin to restart the portal (System status, Restart the portal).",
            "server_tasks",
            urgent=True,
        ),
    ),
    "email": (
        "The portal can't send email",
        2,
        _page(
            "Owners and the board are not getting the portal's emails.",
            "Ask a sysadmin to check the email service on Keys and connections.",
            "keys_connections",
            urgent=True,
        ),
    ),
    "backups": (
        "Backups are not being made",
        2,
        _page(
            "If the server broke now, the newest entries could be lost.",
            "Ask a sysadmin to open Server tasks and take a backup.",
            "server_tasks",
            urgent=True,
        ),
    ),
    # The same check ("backups"), when backups are made and something else is missing.
    "backups_offsite": (
        "Backups are kept only on the portal's own server",
        24,
        _page(
            "The portal is backed up every day, but if the server itself were lost, those "
            "backups would be lost with it.",
            "Ask a sysadmin to check Off-site backups on Keys and connections.",
            "keys_connections",
        ),
    ),
    "backups_drill": (
        "It is time to test that a backup can be restored",
        24,
        _page(
            "The portal is backed up every day. A test that a backup really works is due.",
            "Ask a sysadmin to open Server tasks and run a restore drill.",
            "server_tasks",
        ),
    ),
    "scan_queue": (
        "New uploads wait for their malware scan",
        2,
        _page(
            "Files people upload can't be opened yet.",
            "Nothing: they are scanned once the scanner answers. If it lasts a day, tell a "
            "sysadmin.",
            "documents",
        ),
    ),
    "storage": (
        "The file store does not answer",
        1,
        _page(
            "Documents can't be opened or uploaded.",
            "Ask a sysadmin to look at System status.",
            "server_tasks",
            urgent=True,
        ),
    ),
    "bank_feed": (
        "The bank feed has stopped",
        24,
        _page(
            "New bank lines are not coming in, so payments and bills are not matched.",
            "Open the bank feed: it says what the bank needs, often a new sign-in.",
            "bank_feed",
        ),
    ),
    "bounce_mailbox": (
        "Emails that come back are not noticed",
        24,
        _page(
            "The portal can't tell when an owner's address no longer works.",
            "Ask a sysadmin to check the bounce mailbox on Keys and connections.",
            "keys_connections",
        ),
    ),
    "email_delivery": (
        "The email service's delivery reports have stopped",
        24,
        _page(
            "The portal can't tell which emails arrived.",
            "Ask a sysadmin to check the email service on Keys and connections.",
            "keys_connections",
        ),
    ),
    "usps_tracking": (
        "The tracking of paper mail has stopped",
        24,
        _page(
            "The portal can't tell where a letter is. The letters themselves still go.",
            "Ask a sysadmin to check USPS on Keys and connections.",
            "keys_connections",
        ),
    ),
}

# What a job notices and a person settles (``failed_work.report``): title with how many, work.
REPORTS: dict[str, tuple[str, Work]] = {
    "mailing_invoice": (
        "The cost of {n} mailing{s} was not sent on for approval",
        _page(
            "The letters went. Their invoice is still a draft, so it is not paid.",
            "Open Invoices, look for the draft from the mail service, and submit it.",
            "invoices",
        ),
    ),
    "statements_refused": (
        "The month's statement email reached nobody in {n} home{s}",
        _page(
            "The email service refused every address there, and the portal has "
            "stopped trying. They can read it in My account.",
            "Open Sends to see whose email was refused, and correct the address. Then send the "
            "statement from each home's account.",
            "sends",
            urgent=True,
        ),
    ),
}

# One check, several troubles (core.health.backup_trouble): the board reads which one it is.
SAME_CHECK = {"backups_offsite": "backups", "backups_drill": "backups"}

# The other checks, and why the board is not told of them here.
CHECKS_LEFT_OUT = {
    "database": "without it no page or email works; the outside monitor reports it",
    "disk": "the server's own condition: the sysadmins are emailed",
    "signatures": "the scanner's own condition; files that wait are the scan_queue check",
    "errors": "single page errors: the sysadmins are emailed",
    "jobs": "each failed job is reported here by itself",
    "email_usage": "tells the board itself (comms.usage)",
    "ai_usage": "tells the board itself (core.ai_usage)",
    "inbox": "tells the board itself, once a day (comms.inbox_reader)",
    "dr_test": "tells the board itself (core.dr_test)",
    "record_chain": "tells the board itself (core.record_chain)",
    "memory": "the server's own condition: the sysadmins are emailed",
    "tunnel_network": "the server's own condition: the sysadmins are emailed",
    "tunnel_software": "the server's own condition: the sysadmins are emailed",
    "server_updates": "the server's own condition: the sysadmins are emailed",
    "egress_firewall": "the server's own condition: the sysadmins are emailed",
    "reboot_required": "the server's own condition: the sysadmins are emailed",
    "connections": "the server's own condition: the sysadmins are emailed",
    "storage_growth": "a forecast, not a failure",
    "payments": "each payment problem is an item of its own in My items",
    "payment_failures": "each payment problem is an item of its own in My items",
    "assessment_posting": "tells the board itself (ledger.autopost)",
    "demo_data": "a setting, not a process",
}

# The server's tasks (core.models.HostTask.Kind) need no list: the newest of a kind having
# failed is reported, with these words where the kind matters to the board.
SERVER_EFFECTS = {
    "backup": "The newest entries are not in a backup yet.",
    "prune_backups": "Old backups were not removed. Nothing is lost.",
    "restore_backup": "The portal may not hold the data you expect. Check with the sysadmin "
    "before anyone enters anything.",
    "restore_drill": "It is not proven that the backups can be restored.",
    "restore_drill_offsite": "It is not proven that the off-site backups can be restored.",
    "recovery_kit": "There is no up-to-date recovery kit.",
}
