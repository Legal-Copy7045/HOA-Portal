from django.conf import settings
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from community.services import board_emails
from core import schedule

# Deliberately vague: names stay inside the portal, behind sign-in.
NOTICES = {
    "sysadmin_nominated": "Someone has been nominated as a sysadmin (the person who looks "
    "after the site). A "
    "different board member needs to approve or decline the nomination.",
    "sysadmin_granted": "A sysadmin nomination was approved. The new sysadmin can now manage "
    "the site.",
    "sysadmin_revoked": "A sysadmin's access was ended.",
    "mfa_reset_started": "A board member started a sign-in reset for an account. A "
    "different board member needs to approve it.",
    "mfa_reset_approved": "A sign-in reset was approved. The account's sign-in methods were "
    "removed and the account was signed out everywhere.",
    "board_seat_recorded": "A board seat was recorded. If you did not expect "
    "a new board member, check the People page and the audit log now: board members can "
    "approve invoices, resets and sysadmin nominations.",
    "role_granted": "An ARC, auditor or manager role was granted. Check the "
    "People page if you did not expect it.",
    "board_seat_proposed": "A new board seat was proposed. A different board "
    "member needs to approve or decline it on the Approvals page.",
    "account_change_requested": "An owner asked to change something on their account: "
    "someone on the account or the deed, their own name, or a sale of the home. "
    "A board member (not the owner) can approve or decline it from My items; a sale is "
    "recorded with Transfer to new owner on the home's page.",
    "owner_name_changed": "An owner's name was changed on the association's records (the "
    "old name is kept in the name history). Open the person's page under People to see it.",
    "person_merge_proposed": "A board member proposed merging two records of the same person "
    "(or undoing a merge). A different board member approves or declines it from My items.",
    "person_merged": "Two records of the same person were merged (or a merge was undone). "
    "Open People to see it; a merge can be undone from the merged record.",
    "clarity_changed": "The Microsoft Clarity setting was changed (switched on "
    "or off, or a new project ID). Open Microsoft Clarity under Settings to see it.",
    "clarity_masking_changed": "The Microsoft Clarity masking setting was changed "
    "(Strict, or Show the site's own wording). Open Microsoft Clarity under "
    "Settings to see it.",
    "mail_hold_off": "Mail to the community was opened: the pre-launch mail "
    "hold is off. From now on owners get email, texts and paper mail. The board member "
    "who opened it chose which of the held messages to send (none, all or some); a "
    "summary by count follows. Open Pre-launch message hold under Settings to see it.",
    "mail_hold_on": "The pre-launch message hold was switched back on: only the "
    "board and the sysadmins get email, texts and push until a board member opens mail "
    "again. Open Pre-launch message hold under Settings to see it.",
    "signups_opened": "Sign-ups were opened while the pre-launch message hold is on: owners "
    "now get their sign-in codes, invitations and account emails, and home invitation letters may "
    "go through the print-and-mail service. Statements, notices and everything else stay held. "
    "Open Pre-launch message hold under Settings to see it.",
    "signups_closed": "Sign-ups were closed: account emails and home invitation letters to owners "
    "are held again with everything else while the pre-launch message hold is on. Open "
    "Pre-launch message hold under Settings to see it.",
    "prelaunch_sent": "A pre-launch send went out while the pre-launch message hold is on: "
    "two board members approved one announcement, which is now emailed to the owners with an "
    "email address on file and queued on paper for the rest. Everything else stays held. Open "
    "Owner notices under Paper mail to see it.",
    "prorate_changed": 'The setting "Prorate a new home\'s first month" was changed. '
    "Open Community settings to see it.",
    "test_phone_changed": "The test phone of this test system (System administration, Test "
    "site and demo) was changed. Texts and sign-in codes that no tester should get go to it; "
    "it is never used on the live portal.",
    "household_private_changed": 'The setting "Board members and staff see their own '
    "household's private requests\" was changed. Open Community settings to "
    "see it.",
    "mfa_reset_code_locked": "A sign-in reset code was locked after too many wrong entries. "
    "Someone other than the owner may have been trying it. Contact the owner directly; "
    "start a new reset once you are sure who you are speaking to.",
}


PHOTO_RETRY = RetryStrategy(max_attempts=10, exponential_wait=4)  # over two weeks


@app.task(queue="maintenance", retry=PHOTO_RETRY)
def delete_photo_file(name: str) -> None:
    """The file of a photo already taken off its profile, when the file store didn't answer
    the first time: tried until the store confirms (#481). The name is random."""
    from django.core.files.storage import default_storage

    default_storage.delete(name)


@app.task(queue="email", retry=3)
def notify_board(kind: str) -> int:
    from django.urls import reverse

    page, todo = NEXT.get(kind, ("my_items", "Open My items."))
    body = (
        f"{NOTICES[kind]}\n\nWhat to do: {todo}\n\n"
        f"{settings.PORTAL_BASE_URL}{reverse(page)}\n\n"
        "If you did not expect this, check the Sysadmin activity log and talk to the other "
        f"board members right away.\n\n-- \n{settings.SITE_NAME}"
    )
    from comms.notify import mail_board

    recipients = board_emails()
    mail_board(
        recipients,
        subject=SUBJECTS.get(kind, "Notice"),
        body=body,
        fail_silently=False,
        urgent=kind in URGENT_KINDS,
        area="People and roles",
    )
    return len(recipients)


# Where each notice is acted on, and what to do (0.60.0: every email says it;
# the names stay behind the sign-in, as above).
NEXT = {
    "sysadmin_nominated": (
        "approvals",
        "if you did not make the nomination, approve or decline it on the Approvals page.",
    ),
    "sysadmin_granted": (
        "sysadmin_activity",
        "nothing, if you expected it; the sysadmin's actions show on the activity page.",
    ),
    "sysadmin_revoked": ("people", "nothing, if you expected it."),
    "mfa_reset_started": (
        "approvals",
        "if you did not start it, check with the account's owner, then approve or decline it "
        "on the Approvals page.",
    ),
    "mfa_reset_approved": ("people", "nothing, if you expected it."),
    "board_seat_recorded": ("people", "nothing, if you expected a new board member."),
    "role_granted": ("people", "nothing, if you expected it."),
    "board_seat_proposed": (
        "approvals",
        "if you did not propose it, approve or decline it on the Approvals page.",
    ),
    "account_change_requested": (
        "my_items",
        "a board member who is not the owner approves or declines it from My items.",
    ),
    "person_merge_proposed": (
        "my_items",
        "if you did not propose it, approve or decline it from My items.",
    ),
    "person_merged": ("people", "nothing, if you expected it."),
    "clarity_changed": ("clarity_settings", "nothing, if you expected it."),
    "clarity_masking_changed": ("clarity_settings", "nothing, if you expected it."),
    "mail_hold_off": (
        "mail_hold",
        "nothing, if you expected it; if not, switch the hold back on and talk to the board.",
    ),
    "mail_hold_on": ("mail_hold", "nothing, if you expected it."),
    "signups_opened": (
        "mail_hold",
        "nothing, if you expected it; if not, close sign-ups and talk to the board.",
    ),
    "signups_closed": ("mail_hold", "nothing, if you expected it."),
    "prelaunch_sent": (
        "owner_communications",
        "nothing, if you expected it; if not, talk to the board right away.",
    ),
    "prorate_changed": ("community_settings", "nothing, if you expected it."),
    "household_private_changed": ("community_settings", "nothing, if you expected it."),
    "test_phone_changed": ("my_items", "nothing, if you expected it."),
    "mfa_reset_code_locked": (
        "approvals",
        "contact the owner directly before starting a new reset.",
    ),
}


# Notices about access and sign-in security are never held for a board digest (D133).
URGENT_KINDS = frozenset(
    {
        "sysadmin_nominated",
        "sysadmin_granted",
        "sysadmin_revoked",
        "mfa_reset_started",
        "mfa_reset_approved",
        "role_granted",
        "mfa_reset_code_locked",
        # D173: never held in a digest; the change is about mail itself.
        "mail_hold_off",
        "mail_hold_on",
        # D-PRELAUNCH: an announcement went past the hold.
        "prelaunch_sent",
        # G1: account mail passes the hold, or is held again.
        "signups_opened",
        "signups_closed",
    }
)

# The subject of each notice, after "[Board] " (D64). As vague as the text.
SUBJECTS = {
    "prorate_changed": "Monthly charge setting changed",
    "household_private_changed": "Owner request privacy setting changed",
    "test_phone_changed": "Test phone changed on a test system",
    "sysadmin_nominated": "Sysadmin nomination waiting for approval",
    "sysadmin_granted": "Sysadmin nomination approved",
    "sysadmin_revoked": "Sysadmin role ended",
    "mfa_reset_started": "Sign-in reset waiting for approval",
    "mfa_reset_approved": "Sign-in reset approved",
    "board_seat_recorded": "Board seat recorded",
    "role_granted": "Role granted",
    "board_seat_proposed": "Board seat waiting for approval",
    "account_change_requested": "Account change waiting for approval",
    "mfa_reset_code_locked": "Sign-in reset code locked",
    "owner_name_changed": "An owner's name was changed",
    "person_merge_proposed": "Merge of two people records waiting for approval",
    "person_merged": "Two people records merged",
    "clarity_changed": "Microsoft Clarity setting changed",
    "clarity_masking_changed": "Microsoft Clarity masking setting changed",
    "mail_hold_off": "Mail to the community opened (pre-launch message hold off)",
    "mail_hold_on": "Pre-launch message hold switched back on",
    "prelaunch_sent": "Pre-launch announcement sent to owners",
    "signups_opened": "Owner sign-ups opened",
    "signups_closed": "Owner sign-ups closed",
}


@schedule.local("47 3 * * *")  # daily, 03:47 community time
@app.task(queue="maintenance", queueing_lock="contact_retention")
def contact_retention(timestamp: int) -> int:
    """Clear former owners' contact details under the retention rule, and the cell number
    of a former manager or board member who never had a home here (D-STAFF-CELL)."""
    from community import retention
    from core.policy import SYSTEM

    cells = retention.clear_staff_cells(actor=SYSTEM)  # also while the rule is off
    result = retention.run(actor=SYSTEM)
    return cells + (result.people if result is not None else 0)


@schedule.local("53 3 * * *")  # daily, 03:53 community time
@app.task(queue="maintenance", queueing_lock="register_import_files")
def register_import_files(timestamp: int) -> int:
    """Delete uploaded register files older than REGISTER_IMPORT_FILE_DAYS
    (D54): they hold owners' names and emails. The import records stay.
    Home neighbors files (D176) are removed on the same schedule."""
    from arc import neighbor_import
    from community import register_import

    return register_import.purge_old_files() + neighbor_import.purge_old_files()


@app.task(queue="default")
def read_governing_documents(reading_id: int) -> int:
    """Read the listed governing documents with Gemini for the setup wizard
    and store what checks out as proposals (D103). Claimed once (queued to
    running), so a second run of the same job does nothing."""
    from community.docread import run_reading

    return run_reading(reading_id)


@app.task(queue="maintenance")
def read_scanned_document(reading_id: int) -> int:
    """Read a scanned governing document twice (Tesseract through OCRmyPDF,
    then Gemini), compare the readings and file the searchable copy
    (D-SCAN-TEXT). Claimed once (queued to running), so a second run of the
    same job does nothing."""
    from community.scantext import run

    return run(reading_id)


@app.task(queue="maintenance", queueing_lock="refresh_assistant_library")
def refresh_assistant_library() -> None:
    """Rebuild the help assistant's library after a scanned document was read
    or a line checked (D-SCAN-TEXT), so search and the amendment tools see it
    without waiting for someone to ask the assistant. Cheap when unchanged."""
    from community.assistant import ensure_library

    ensure_library()


@app.periodic(cron="7,22,37,52 * * * *")  # every 15 minutes
@app.task(queue="maintenance", queueing_lock="scan_text_sweep")
def scan_text_sweep(timestamp: int) -> int:
    """Queue a reading of each listed governing document that is a scan and
    has none yet (its malware scan just passed), or is due a retry
    (D-SCAN-TEXT). Nothing to do is a few quick reads."""
    from community.scantext import sweep

    return sweep()


@app.task(queue="email", retry=0)
def send_queued_transfer_invitations(
    lot_id: int, person_ids: list, actor_id: int, attempt: int = 1
) -> int:
    """Transfer to new owner: invitations the daily cap held back, sent the
    next day as the board member who confirmed the transfer. Only ids
    travel through the queue."""
    from community.transfer_flow import send_queued

    return send_queued(lot_id, person_ids, actor_id, attempt)


@app.periodic(cron="41 * * * *")  # hourly
@app.task(queue="maintenance", queueing_lock="login_background_renditions")
def login_background_renditions(timestamp: int) -> int:
    """Make the smaller AVIF and WebP copies of the sign-in background in use
    when it has none (a picture uploaded before 0.90.x, or one whose copies
    failed at upload). Nothing to do is two quick reads."""
    from community import branding

    return branding.make_missing_renditions()


@schedule.local("23 4 * * *")  # daily, 04:23 community time
@app.task(queue="maintenance", queueing_lock="assistant_purge")
def assistant_purge(timestamp: int) -> int:
    """The help assistant (D-ASSISTANT): delete questions older than
    ``assistant.keep_days`` and the per-person counts older than 40 days."""
    from community import assistant

    return assistant.purge()


@schedule.local("40 22 * * *")  # daily, 22:40 community time
@app.task(queue="maintenance", queueing_lock="assistant_learn_synonyms")
def assistant_learn_synonyms(timestamp: int) -> int:
    """The help assistant (D-ASSISTANT-SYNONYMS): learn the library's words
    for the everyday words in today's unanswered questions. At most one AI
    request a day, none when nothing is new or the AI can't be used."""
    from community import assistant

    return assistant.learn_synonyms()


@app.periodic(cron="2,17,32,47 * * * *")  # every 15 minutes; reads when the board's interval says
@app.task(queue="maintenance", queueing_lock="helper_weather")
def helper_weather(timestamp: int) -> bool:
    """The weather right now (D-ACORN-WEATHER, D-WEATHER-WIDGET): read the community's current
    weather every ``weather.read_minutes`` and keep it for the helper's welcome and the
    dashboard, and the weather page's radar loop. Nothing is read while neither shows it, or
    without the community's location."""
    from community import weather_now

    if not weather_now.wanted():
        return False
    # The weather first: a slow radar never delays it (stand-in SIR-003/506).
    read = weather_now.due() and weather_now.refresh() is not None
    if weather_now.dashboard_on():
        # The weather page's radar loop (D-WEATHER-RADAR): only while the page can show it, on
        # every tick (no key, no quota), within its own time limit; a radar failure never
        # fails the weather's read.
        from community import weather_radar

        if weather_radar.due():
            try:
                weather_radar.refresh()
            except Exception:  # logged; the weather above is already read
                import logging

                logging.getLogger(__name__).warning("weather radar read failed")
    return read
