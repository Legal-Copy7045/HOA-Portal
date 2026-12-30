"""Which environment this portal is: the live portal or the test box (D132).

``ENVIRONMENT`` is read once, from the server's environment, when the
settings load: ``production`` (the default, so a forgotten value gets the
strict rules) or ``test``. The test box runs the same release on a masked
copy of production (core/maskcopy.py) and must never reach a real person or
a real account, so with ``ENVIRONMENT=test``:

* every page shows a red "TEST — not the live portal" banner (signed in or
  not), and System status says what is redirected;
* every outgoing email goes to one test inbox (``TEST_EMAIL_INBOX``); with
  none set, nothing is sent at all (the send fails and says why);
* text messages (when set up) go to one test phone number
  (``TEST_SMS_NUMBER``); with none set, no text is sent;
* push notifications are off;
* Stripe live keys are refused (test keys only), and so are live bank feeds
  (only the SimpleFIN demo bridge, which holds no real account);
* the people-facing scheduled jobs (statements, reminders, automatic
  payments, digests) are paused; a sysadmin runs one by hand from Server
  tasks when a test needs it (``run_by_hand``).

Each guard sits where the thing is sent or charged, so no caller can go
around it. Nothing here is a credential.
"""

from __future__ import annotations

import contextlib
import logging
from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings

logger = logging.getLogger(__name__)

PRODUCTION, TEST = "production", "test"
CHOICES = (PRODUCTION, TEST)
BANNER_TEXT = "TEST — not the live portal"


def current() -> str:
    return getattr(settings, "ENVIRONMENT", PRODUCTION)


def is_test() -> bool:
    return current() == TEST


def is_production() -> bool:
    return current() == PRODUCTION


# --- Email, texts, push -----------------------------------------------------------------


class TestInboxMissing(OSError):
    """The test box has no TEST_EMAIL_INBOX: it sends nothing (D132)."""

    code = "test_inbox_missing"

    def __init__(self):
        super().__init__("The test box sends email only to TEST_EMAIL_INBOX, which is not set.")


def email_target() -> str:
    """Where every email goes, or "" to send it as addressed. On the test box
    the test inbox, and a refusal when there is none."""
    if is_test():
        inbox = (getattr(settings, "TEST_EMAIL_INBOX", "") or "").strip()
        if not inbox:
            raise TestInboxMissing()
        return inbox
    return getattr(settings, "EMAIL_REDIRECT_ALL_TO", "") or ""


def sms_target() -> str | None:
    """None: send to the number given. On the test box the test number, or ""
    (send no text) when none is set."""
    if not is_test():
        return None
    from comms import testphone

    return testphone.number()


def _live_portal() -> bool:
    return is_production() and getattr(settings, "DEPLOYMENT_STAGE", "") == "production"


def _test_phone() -> dict:
    from comms import testphone

    return testphone.status()


def push_allowed() -> bool:
    return not is_test()


# --- Payments and bank feeds ------------------------------------------------------------

LIVE_STRIPE_REFUSED = "This is the test box: Stripe live keys are refused here (test keys only)."
SIMPLEFIN_DEMO_BRIDGE = "beta-bridge.simplefin.org"
LIVE_BANK_REFUSED = (
    "This is the test box: bank feeds are refused here "
    f"(only the SimpleFIN demo bridge, {SIMPLEFIN_DEMO_BRIDGE}, is allowed)."
)


def stripe_live_refused() -> bool:
    return is_test()


# EXP-001 (0.55.0 full check): the print-and-mail services never mail a real
# letter, or charge the real account, from the test box; D163 (owner
# 2026-12-01): nor from any other test system (the POC, local development:
# the gate of View as a person), where paper mail is test mode only too.
LIVE_MAIL_REFUSED = "This is a test system: PostGrid live keys are refused here (test keys only)."
DOCUPOST_REFUSED = (
    "This is a test system: DocuPost sends nothing from here (its token cannot show "
    "whether it is in Sandbox Mode before a letter is sent)."
)


CLICK2MAIL_LIVE_REFUSED = (
    "This is a test system: Click2Mail's production site is refused here (staging only)."
)


def mail_live_refused() -> bool:
    if is_test():
        return True
    from core.preview import person_preview_allowed

    return person_preview_allowed()


def bank_environment_allowed(bridge_host: str) -> bool:
    """Only the SimpleFIN demo bridge on the test box (it holds no real
    account; D123). ``bridge_host`` is the host the feed would read from. Any
    provider that reads a real account (the live bridge included) is
    refused here."""
    if not is_test():
        return True
    return (bridge_host or "").strip().lower() == SIMPLEFIN_DEMO_BRIDGE


# --- People-facing scheduled jobs -------------------------------------------------------


@dataclass(frozen=True)
class Job:
    name: str  # the procrastinate task's name
    label: str
    path: str  # module.function of the task


PEOPLE_FACING_JOBS: tuple[Job, ...] = (
    Job(
        "send_statement_emails", "Monthly statements by email", "ledger.tasks.send_statement_emails"
    ),
    Job("courtesy_reminders", "Courtesy payment reminders", "ledger.tasks.courtesy_reminders"),
    Job("dues_reminder_texts", "Payment reminder texts", "comms.tasks.dues_reminder_texts"),
    Job("autopay", "Automatic payments (charges)", "payments.tasks.autopay"),
    Job("weekly_digest", "Weekly digest emails", "comms.tasks.weekly_digest"),
    Job("event_reminders", "Event reminders", "comms.tasks.event_reminders"),
    Job(
        "resolution_summary",
        "Daily summary of resolutions passed",
        "governance.tasks.resolution_summary",
    ),
    Job(
        "vote_deadline_reminders",
        "Vote deadline reminders",
        "governance.tasks.vote_deadline_reminders",
    ),
    Job(
        "compliance_reminders",
        "Compliance reminders to the board",
        "operations.tasks.compliance_reminders",
    ),
    Job("rain_watch", "Rain watch (after-storm inspections)", "operations.tasks.rain_watch"),
    Job(
        "inspection_reminders",
        "Inspection reminders",
        "operations.tasks.inspection_reminders",
    ),
    Job("renewal_reminders", "Renewal reminders to the board", "documents.tasks.renewal_reminders"),
    Job(
        "arc_approval_reminders",
        "Reminders to acknowledge an ARC approval",
        "arc.tasks.arc_approval_reminders",
    ),
    Job(
        "invitation_last_days",
        "Reminders before an invitation's link runs out",
        "accounts.tasks.invitation_last_days",
    ),
    Job(
        "connector_reminders",
        "Reminders to renew a Claude connection",
        "accounts.tasks.connector_reminders",
    ),
    Job(
        "owner_comm_reminders",
        "Reminders to mail owner notices' paper letters",
        "comms.tasks.owner_comm_reminders",
    ),
    Job("mail_statements", "Paper statements mailed by the portal", "comms.tasks.mail_statements"),
    Job(
        "collection_notices",
        "First two collection notices sent by the portal",
        "ledger.tasks.collection_notices",
    ),
    Job(
        "owner_notices",
        "Standard budget and board meeting notices sent by the portal",
        "comms.tasks.owner_notices",
    ),
    Job(
        "vendor_reminders",
        "Requests to vendors for insurance certificates and W-9s",
        "operations.tasks.vendor_reminders",
    ),
    Job(
        "learned_rules",
        "Monthly list of new bank line rules for the board",
        "ledger.tasks.learned_rules",
    ),
    Job(
        "volunteer_reminders",
        "Volunteer turn reminders and gap alerts",
        "operations.tasks.volunteer_reminders",
    ),
    Job(
        "owner_setup_reminders",
        "Reminders to owners who stopped partway through their setup",
        "accounts.tasks.owner_setup_reminders",
    ),
    Job(
        "esign_daily",
        "Signature reminders and new board members' standing acknowledgments",
        "documents.tasks.esign_daily",
    ),
)
JOBS_BY_NAME = {j.name: j for j in PEOPLE_FACING_JOBS}

_by_hand: ContextVar[str] = ContextVar("environment_job_by_hand", default="")


@contextlib.contextmanager
def by_hand(name: str):
    token = _by_hand.set(name)
    try:
        yield
    finally:
        _by_hand.reset(token)


def paused(name: str) -> bool:
    """True when the people-facing job ``name`` must not run now: on the test
    box, unless a sysadmin started this very job by hand; anywhere, right
    after a restore from a backup (``core.restored``)."""
    if name not in JOBS_BY_NAME:
        raise KeyError(f"{name} is not a people-facing job")
    if _by_hand.get() == name:
        return False
    if not is_test():
        # After a restore from a backup, until the payments made since it are
        # known (core/restored.py): nobody is charged twice or chased.
        from core import restored

        if restored.holding():
            logger.info("environment.job_held_after_restore", extra={"job": name})
            return True
        return False
    logger.info("environment.job_paused", extra={"job": name})
    return True


class RunRefused(Exception):
    """Shown to the person as is."""


def run_by_hand(actor, name: str, *, request=None) -> None:
    """Server tasks -> Paused jobs (test box only): queue one paused job to run
    once, now. Sysadmins only; audited by job name."""
    from audit.services import record_event
    from core import demo_mode, policy

    demo_mode.refuse_switched(request, error=RunRefused)
    policy.require(actor, "system.run_task")
    if not is_test():
        raise RunRefused("Scheduled jobs are paused only on the test box.")
    if name not in JOBS_BY_NAME:
        raise RunRefused("That is not one of the paused jobs.")
    from core.tasks import run_paused_job

    run_paused_job.defer(name=name)
    record_event("system.paused_job_run", actor=actor, request=request, metadata={"job": name})


def run_job_now(name: str):
    """The worker side of ``run_by_hand``: call the job with the pause lifted
    for it alone. A statement run needs its month: the current one."""
    import time

    from django.utils import timezone
    from django.utils.module_loading import import_string

    job = JOBS_BY_NAME[name]
    task = import_string(job.path)
    with by_hand(name):
        if name == "send_statement_emails":
            today = timezone.localdate()
            return task(year=today.year, month=today.month)
        return task(timestamp=int(time.time()))


# --- What System status and the banner show ---------------------------------------------


def summary() -> dict:
    """For System status: which environment, and where things go. Addresses
    and numbers are the operator's own test inbox and phone, shown to
    sysadmins only."""
    test = is_test()
    # Owner 2026-12-02: the development site (demo data, mail to testers
    # only, D163) said "Production". It is not the test box either.
    from comms import testmail

    dev = not test and testmail.active()
    return {
        "name": current(),
        "test": test,
        "dev": dev,
        "label": "Test box" if test else ("Development site" if dev else "Production"),
        "email_inbox": (getattr(settings, "TEST_EMAIL_INBOX", "") or "") if test else "",
        # The test phone (owner 2026-12-08): set or not and its last four
        # digits only, never the whole number (comms/testphone.py).
        "test_phone": _test_phone() if not _live_portal() else None,
        "paused_jobs": [j.label for j in PEOPLE_FACING_JOBS] if test else [],
    }
