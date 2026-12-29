"""Before any reminder goes out, the portal checks that it is still needed (owner
2026-12-27, D-STILL-NEEDED: "before sending reminders, check whether the reminder is
needed").

A reminder asks somebody to do something that may have been done, decided or called off
since the list of reminders was made: while the run was going, while the email waited for a
weekly summary or a board digest, while it was tried again, or while the message hold kept
it. So each kind of reminder has one check here, in the module that owns the record, which
reads the record as it is at that moment.

* A sender asks ``still(ref(key, ...))`` for each reminder right before it goes, or passes
  the reference as ``reminder=`` to ``comms.notify`` or ``comms.board_notice``, which ask
  again after the commit, before a later try, and before a digest lists it.
* The message hold asks ``about_done`` before it releases a reminder it kept.
* A sender that makes the check itself under the record's lock is listed with where
  (``inside``).

A new reminder is added here: ``core/tests/test_reminders_guard.py`` fails for a function
that reminds people and is not listed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from importlib import import_module

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reminder:
    key: str
    what: str  # who is reminded of what
    senders: tuple[str, ...]  # "module:function"
    check: str = ""  # "module:function" (args, user) -> bool
    inside: str = ""  # or where the sender checks it itself, under the record's lock
    abouts: tuple[str, ...] = ()  # core.email.mail_about areas whose id alone is the reference


REMINDERS: tuple[Reminder, ...] = (
    Reminder(
        "arc_neighbor",
        "A neighbor asked to acknowledge a project",
        ("arc.signoffs:_remind", "arc.signoffs:send_signoffs"),
        "arc.signoffs:reminder_needed",
        abouts=("arc_signoff",),
    ),
    Reminder(
        "arc_ack",
        "The owners asked to acknowledge an ARC approval",
        ("arc.approval_notice:send_reminder", "arc.approval_notice:run_reminders"),
        "arc.approval_notice:reminder_needed",
        abouts=("arc_ack",),
    ),
    Reminder(
        "arc_appeal",
        "The owners of a denied request, before the last day to appeal",
        ("arc.appeals:_remind", "arc.appeals:run_reminders"),
        "arc.appeals:reminder_needed",
        abouts=("arc_appeal_reminder",),
    ),
    Reminder(
        "arc_review",
        "Reviewers who have not voted, before the review ends",
        ("arc.review_emails:_remind", "arc.review_emails:run_reminders"),
        "arc.review_emails:reminder_needed",
        abouts=("arc_review_due", "arc_review_started"),
    ),
    Reminder(
        "arc_completion",
        "The applicant asked to mark an approved project complete",
        ("arc.completion:run_reminders",),
        "arc.completion:reminder_needed",
        abouts=("arc_completion",),
    ),
    Reminder(
        "arc_vote",
        "One reviewer reminded by a colleague to vote",
        ("arc.services:remind_voter",),
        inside="reads the request, the voters and the votes under the request's lock",
    ),
    Reminder(
        "vote",
        "Owners of homes that have not voted, before a vote or election closes",
        ("governance.window:send_reminders", "governance.window:_remind"),
        "governance.window:reminder_needed",
    ),
    Reminder(
        "board_consent",
        "Board members who have not answered a written consent",
        ("governance.agenda:send_reminders",),
        "governance.agenda:reminder_needed",
    ),
    Reminder(
        "nominee",
        "A nominee who has not accepted or declined",
        ("governance.elections:remind_nominee",),
        inside="takes the candidate's row only while it is unanswered",
    ),
    Reminder(
        "event",
        "People going to an event, the day before",
        ("comms.rsvp:send_reminders",),
        "comms.rsvp:reminder_needed",
    ),
    Reminder(
        "volunteer_turn",
        "The holder of a volunteer turn, before it and on its last day",
        ("operations.volunteering:send_reminders", "operations.volunteering:_send_reminders"),
        "operations.volunteering:turn_reminder_needed",
    ),
    Reminder(
        "volunteer_gap",
        "Backups and runners, about a turn that is open or not marked done",
        ("operations.volunteering:send_reminders", "operations.volunteering:_send_reminders"),
        "operations.volunteering:gap_reminder_needed",
    ),
    Reminder(
        "volunteer_shift",
        "People on a shift, and its runners",
        ("operations.volunteer_shifts:send_reminders",),
        "operations.volunteer_shifts:reminder_needed",
    ),
    Reminder(
        "volunteer_call",
        "Helpers and runners, about a request for help",
        ("operations.volunteer_calls:send_reminders",),
        "operations.volunteer_calls:reminder_needed",
    ),
    Reminder(
        "inspection",
        "Whoever is to make an inspection",
        ("operations.inspections:send_reminders",),
        "operations.inspections:reminder_needed",
    ),
    Reminder(
        "compliance",
        "The board, about dates on the compliance calendar",
        ("operations.services:send_compliance_reminders",),
        "operations.services:compliance_reminder_needed",
    ),
    Reminder(
        "renewals",
        "The board, about policies, certificates and contracts that run out",
        ("documents.renewals:send_reminders",),
        "documents.renewals:reminder_needed",
    ),
    Reminder(
        "refund",
        "The board, about an approved refund not made",
        ("payments.refund_requests:remind",),
        "payments.refund_requests:reminder_needed",
    ),
    Reminder(
        "owner_setup",
        "An owner who stopped partway through setting up their account",
        ("community.owner_setup:remind_stalled",),
        "community.owner_setup:reminder_needed",
    ),
    Reminder(
        "invitation",
        "Somebody invited who has not signed up",
        (
            "accounts.services:remind_pending",
            "accounts.services:enqueue_reminder",
            "accounts.rollout:send_reminders",
            "accounts.invite_last_days:send",
        ),
        inside="accounts.services.send_invitation_email reads the invitation under its lock",
    ),
    Reminder(
        "claude_connection",
        "A board member whose Claude connection ends soon",
        ("accounts.connector_renew:send_reminders", "accounts.connector_renew:_remind"),
        inside="accounts.connector_renew._remind reads the connection again under its lock",
    ),
    Reminder(
        "invitation_board",
        "The board, about invited owners who have not signed up",
        ("accounts.rollout:weekly_board_nudge",),
        "accounts.rollout:nudge_needed",
    ),
    Reminder(
        "owner_comm",
        "The board, about paper letters not marked mailed",
        ("comms.owner_comms:send_reminders", "comms.owner_comms:_remind"),
        inside="reads the notice's state again under its lock",
    ),
    Reminder(
        "dues_text",
        "Owners who chose a text before the payment is due",
        ("comms.texts:queue_dues_reminders",),
        inside="comms.texts._still_wanted, right before each text",
    ),
    Reminder(
        "past_due",
        "Owners with a past-due balance, once a month",
        (
            "ledger.accounting:send_courtesy_reminders",
            "ledger.collection_policy:send_reminder",
            "ledger.collection_auto:_remind",
            "ledger.bulk_actions:_remind",
        ),
        inside="reads what the home owes right before its email",
    ),
    Reminder(
        "esign",
        "Signers whose turn it is",
        ("documents.esign:send_reminders", "documents.esign:remind"),
        inside="reads the envelope under its lock, and each signer after the commit",
    ),
    Reminder(
        "emergency_sheet",
        "Sysadmins and the board, about the printed emergency sheet",
        ("core.emergency_sheet:remind", "core.tasks:emergency_sheet_reminder"),
        inside="reads the sheet's state at the start of its one short run",
    ),
    Reminder(
        "vendor_documents",
        "Vendors asked for a certificate or W-9",
        ("operations.vendor_chase:run",),
        inside="operations.vendor_onboarding.resend_link refuses a request that was answered",
    ),
)
BY_KEY = {r.key: r for r in REMINDERS}
BY_ABOUT = {about: r for r in REMINDERS for about in r.abouts}


def ref(key: str, *args) -> str:
    """The reference kept with a reminder: "event:12"."""
    if not BY_KEY[key].check:
        raise LookupError(f"{key} has no check of its own")
    return f"{key}:{'/'.join(str(a) for a in args)}"


def _ask(reminder: Reminder, args: list[str], user) -> bool:
    module, _, name = reminder.check.partition(":")
    return bool(getattr(import_module(module), name)(args, user))


def needed(reference: str, user=None) -> bool:
    """Whether the reminder still asks for something. ``user``: whom it goes to, where the
    answer can differ from person to person."""
    key, _, rest = reference.partition(":")
    return _ask(BY_KEY[key], [a for a in rest.split("/") if a], user)


def still(reference: str, user=None) -> bool:
    """What senders ask: "" (no reminder) goes, and so does one whose check fails, because
    a fault must not lose somebody's reminder."""
    if not reference:
        return True
    try:
        return needed(reference, user)
    except Exception:
        logger.exception("reminders.check_failed", extra={"reminder": reference.partition(":")[0]})
        return True


def about_done(about: str, user=None) -> bool:
    """Whether an email the message hold kept is a reminder nobody needs any more.
    ``about``: the ``mail_about`` area and id it was sent with."""
    area, _, pk = (about or "").partition(":")
    reminder = BY_ABOUT.get(area)
    if reminder is None or not pk:
        return False
    return not still(f"{reminder.key}:{pk}", user)
