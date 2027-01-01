import contextlib
import datetime
import logging

from django.conf import settings
from django.core.mail import EmailMessage, send_mail
from django.urls import reverse
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from comms.models import Announcement, Audience
from comms.services import owners_by_email_without_sign_in, recipients_for
from core import schedule
from core.email import EmailUnavailable
from core.site_name import short_name
from core.text import single_line

logger = logging.getLogger(__name__)

# Sending in the worker: tried again after about 25 s, 2 min, 10 min and
# 52 min when the relay could not be reached or refused for now.
EMAIL_RETRY = RetryStrategy(max_attempts=5, exponential_wait=5, retry_exceptions={EmailUnavailable})

ANNOUNCEMENT_ABOUT = "announcement"  # core.email.mail_about


@app.task(queue="email", retry=EMAIL_RETRY)
def email_announcement(announcement_id: int) -> int:
    """One email to each address. One the mail service refuses never stops the
    others, and a retry goes only to the addresses it has not taken yet.
    Owners who chose email and can't sign in get the announcement itself.
    Returns how many addresses have it."""
    from comms.bounces import address_hash
    from comms.models import OutgoingEmail
    from core.email import mail_about
    from core.scoping import system_access

    announcement = Announcement.objects.get(pk=announcement_id)
    if not Announcement.objects.current().filter(pk=announcement_id).exists():
        return 0  # taken down or corrected before the email went out
    link = settings.PORTAL_BASE_URL + reverse("announcement_detail", args=[announcement.pk])
    attached, file = "", None
    if announcement.attachment_id:
        from documents import mail_attachments

        attached = f"{mail_attachments.line(announcement.attachment)}\n\n"
        try:
            file = mail_attachments.email_file(announcement.attachment)
        except mail_attachments.AttachmentError as exc:
            # Nobody gets the email without it: tried again, as when the relay is away.
            raise EmailUnavailable(str(exc)) from exc
    prefix = "URGENT: " if announcement.urgent else ""
    volunteer = ""
    if announcement.volunteer_activity_id:
        # D-VOLUNTEER: volunteering needs a login (owner 2026-12-18).
        volunteer = (
            "To sign up, sign in and choose Volunteer. Volunteering needs a login: "
            "if you don't have one, reply to this email to ask the board for one.\n\n"
        )
    body = (
        f"{settings.SITE_NAME} has a new announcement:\n\n"
        f"  {announcement.title}\n\nRead it here (sign in first):\n{link}\n\n"
        f"{attached}{volunteer}-- \n"
        f"{settings.SITE_NAME}"
    )
    with system_access("announcement email: who has it"):
        have = set(
            OutgoingEmail.objects.filter(
                about=f"{ANNOUNCEMENT_ABOUT}:{announcement.pk}"
            ).values_list("address_hash", flat=True)
        )
    full = (
        f"{settings.SITE_NAME} has a new announcement:\n\n"
        f"{announcement.title}\n\n{announcement.body}\n\n{attached}{volunteer}-- \n"
        f"{settings.SITE_NAME}"
    )
    no_sign_in = (
        {a.strip().lower(): a for a in owners_by_email_without_sign_in()}
        if announcement.audience == Audience.MEMBERS
        else {}
    )
    to = {a.strip().lower(): a for a in recipients_for(announcement.audience)} | no_sign_in
    reached, failed = 0, None
    for key, address in to.items():
        if address_hash(address) in have:
            reached += 1
            continue
        try:
            with mail_about(ANNOUNCEMENT_ABOUT, announcement.pk):
                subject = f"[{short_name()}] {prefix}{single_line(announcement.title)}"
                text = full if key in no_sign_in else body
                if file is None:
                    send_mail(subject, text, None, [address])
                else:
                    EmailMessage(subject, text, None, [address], attachments=[file]).send()
        except Exception as exc:  # one refused address never stops the others
            if not isinstance(failed, EmailUnavailable):
                failed = exc  # the one the worker tries again for wins
            continue
        reached += 1
    Announcement.objects.filter(pk=announcement.pk).update(emailed_count=reached)
    if failed is not None:
        raise failed
    return reached


@app.task(queue="email", retry=3)
def email_committee_announcement(announcement_id: int) -> int:
    """A social committee's own announcement (0.72.0): sent under the
    committee's sender name, each reply going to that person's conversation
    with the committee (comms.social)."""
    from comms import social

    announcement = Announcement.objects.get(pk=announcement_id)
    if announcement.from_committee_id is None or announcement.emailed_count:
        return 0
    if not Announcement.objects.current().filter(pk=announcement_id).exists():
        return 0
    sent = social.email_announcement(announcement)
    Announcement.objects.filter(pk=announcement.pk).update(emailed_count=sent)
    return sent


@schedule.local("13 7 * * 1")  # Monday mornings (community time)
@app.task(queue="email", queueing_lock="weekly_digest")
def weekly_digest(timestamp: int) -> int:
    from comms.notify import send_digests
    from core import environment

    if environment.paused("weekly_digest"):  # the test box (D132)
        return 0

    return send_digests(until=datetime.datetime.fromtimestamp(timestamp, datetime.UTC))


@schedule.local("5 7 * * *")  # each morning (community time) (D133)
@app.task(queue="email", queueing_lock="board_digest_daily", retry=3)
def board_digest_daily(timestamp: int) -> int:
    from comms.board_digest import send_digests

    return send_digests("daily")


@schedule.local("10 7 * * 1")  # Monday morning (community time) (D133)
@app.task(queue="email", queueing_lock="board_digest_weekly", retry=3)
def board_digest_weekly(timestamp: int) -> int:
    from comms.board_digest import send_digests

    return send_digests("weekly")


# Its own queue, and one push job at a time (lock), so slow or unreachable push
# services never hold up email: the worker runs more than one job at once
# (docker/entrypoint.sh) and push can take only one of those slots (R2-007).
@app.task(queue="push", lock="push", retry=2)
def send_push(user_ids: list[int], title: str, path: str, reminder: str = "") -> dict:
    """Push a title and a portal path to these logins' devices (a ``reminder`` of
    ``core.reminders`` only while it is still needed)."""
    from comms.push import deliver

    return deliver(user_ids, title=title, path=path, reminder=reminder)


@app.periodic(cron="37 * * * *")  # hourly: events starting within the next day
@app.task(queue="email", queueing_lock="event_reminders")
def event_reminders(timestamp: int) -> int:
    """Remind people going to an event the day before (events that asked
    for it). Each event is reminded once."""
    from comms.rsvp import send_reminders
    from core import environment

    if environment.paused("event_reminders"):  # the test box (D132)
        return 0

    return send_reminders()


# The first try is 5 minutes after the bounce was read; then 1, 2, 3 ... hours later, about a day.
PAPER_RETRY = RetryStrategy(max_attempts=7, wait=3600, linear_wait=3600)


@app.task(queue="email", retry=PAPER_RETRY)
def bounced_notice_on_paper(person_id: int, about: str) -> list[int]:
    """The paper copy of a notice whose email bounced, when making it at once
    failed (comms.bounces). Made once, however often this runs, and not for a
    home the board has sent its paper copy to meanwhile."""
    from comms.bounces import homes_done
    from comms.owner_comms import on_bounce

    return on_bounce(person_id, about, skip=homes_done(person_id, about))


@app.task(queue="email", retry=0)
def send_urgent_sms(notice_id: int) -> dict:
    """Text an urgent notice to those who opted in (once: no retries,
    so nobody gets the same text twice)."""
    from comms.sms import deliver_urgent_notice

    return deliver_urgent_notice(notice_id)


@app.task(queue="email", queueing_lock="send_texts", lock="texts", retry=0)
def send_texts() -> dict:
    """Dues reminders and payment texts just queued (D-TEXT-CHOICES)."""
    from comms.texts import send_queued
    from core import restored

    if restored.holding():  # after a restore: what the backup had waiting may be sent already
        return {"held": True}
    return send_queued()


@app.periodic(cron="*/10 * * * *")  # what waited for the morning, or a missed job
@app.task(queue="email", queueing_lock="texts_sweep", lock="texts", retry=0)
def texts_sweep(timestamp: int) -> dict:
    from comms import sms, sms_helper
    from comms.texts import send_queued
    from core import restored

    removed = sms.forget_old_codes()
    sms_helper.forget()
    if restored.holding():  # after a restore: until the payments since the backup are known
        return {"held": True, "codes_removed": removed}
    return {**send_queued(), "codes_removed": removed}


@app.periodic(cron="* * * * *")  # every minute; only with "sms_helper" on
@app.task(queue="email", queueing_lock="answer_texts", lock="answer_texts", retry=0)
def answer_texts(timestamp: int) -> dict:
    """Read the texts sent to the portal's number and let the helper answer (D-SMS-HELPER)."""
    return _answer_texts()


@app.task(queue="email", queueing_lock="answer_texts_again", lock="answer_texts", retry=0)
def answer_texts_again() -> dict:
    """The same a few seconds later, while someone is texting."""
    return _answer_texts()


def _answer_texts() -> dict:
    from django.db import transaction
    from procrastinate.exceptions import AlreadyEnqueued

    from comms import sms_helper

    found = sms_helper.poll()
    if found.pop("again", False):
        soon = answer_texts_again.configure(schedule_in={"seconds": sms_helper.AGAIN_SECONDS})
        with contextlib.suppress(AlreadyEnqueued), transaction.atomic():
            soon.defer()
    return found


@schedule.local("20 10 * * *")  # each morning (community time)
@app.task(queue="email", queueing_lock="dues_reminder_texts", retry=0)
def dues_reminder_texts(timestamp: int) -> int:
    """Text the owners who chose dues reminders, a few days before the due day."""
    from comms.texts import queue_dues_reminders
    from core import environment

    if environment.paused("dues_reminder_texts"):  # the test box (D132)
        return 0
    return queue_dues_reminders()


@app.periodic(cron="41 */4 * * *")  # every 4 hours; only with "usps_tracking" on and set up
@app.task(queue="maintenance", queueing_lock="usps_tracking")
def usps_tracking(timestamp: int) -> dict:
    """Read new USPS scans of barcoded paper mail (D60): pull only."""
    from comms.usps_tracking import poll

    return poll()


@app.periodic(cron="23 */3 * * *")  # every 3 hours; only with "print_mail_service" on and a key
@app.task(queue="maintenance", queueing_lock="poll_print_mail")
def poll_print_mail(timestamp: int) -> dict:
    """Read the status of letters sent through PostGrid, DocuPost or Click2Mail
    (D155): pull only."""
    from comms import print_mail

    if not print_mail.active():
        return {"state": "off"}
    return print_mail.poll()


@app.periodic(cron="7,27,47 * * * *")  # every 20 minutes; only with "bounce_tracking" on and set up
@app.task(queue="maintenance", queueing_lock="poll_bounces")
def poll_bounces(timestamp: int) -> dict:
    """Read bounced email from the bounce mailbox (D74): pull only, IMAP over TLS."""
    from comms import bounces

    if not bounces.active():
        return {"state": "off"}
    return bounces.poll()


@app.periodic(cron="*/2 * * * *")  # every 2 minutes; only with "inbox" on and connected
@app.task(queue="maintenance", queueing_lock="poll_inbox")
def poll_inbox(timestamp: int) -> dict:
    """Read the association inbox (0.70.0): IMAP over TLS, pull only; read
    mail moves to Portal imported, nothing is deleted."""
    from comms import inbox_reader

    if not inbox_reader.active():
        return {"state": "off"}
    return inbox_reader.poll()


@app.periodic(cron="1-59/2 * * * *")  # every 2 minutes; only for addresses switched on
@app.task(queue="maintenance", queueing_lock="read_inbox_documents", lock="read_inbox_documents")
def read_inbox_documents(timestamp: int) -> dict:
    """Read the documents in new email to the addresses the board chose
    (D-EMAIL-DOC). Apart from ``poll_inbox``, so a slow AI service never
    holds up the mail."""
    from comms import inbox_documents, inbox_reader

    if not inbox_reader.active():
        return {"state": "off"}
    return inbox_documents.read_new()


@schedule.local("41 3 * * *")  # nightly (community time)
@app.task(queue="maintenance", queueing_lock="inbox_daily")
def inbox_daily(timestamp: int) -> dict:
    """The association inbox's daily jobs: remove stored originals past the
    keeping period (Community settings), send the connection test, and tell
    the board once a day while the inbox is failing."""
    from comms import inbox, inbox_reader, inbox_receive

    removed = inbox_receive.retention()
    if not inbox.feature_on():
        return {"state": "off", "removed": removed}
    return {**inbox_reader.daily(), "removed": removed}


@schedule.local("20 7 * * *")  # each morning (community time); only with "inbox" on
@app.task(queue="email", queueing_lock="inbox_digest_daily", retry=2)
def inbox_digest_daily(timestamp: int) -> int:
    """The daily Inbox email to board members (0.74.0): counts and the
    oldest waiting emails by number and age, never message text. Each board
    member can turn it off for their own login (the Inbox page)."""
    from comms import inbox_speed

    return inbox_speed.send_daily()


@app.periodic(cron="2-59/5 * * * *")  # every 5 minutes; only with SMTP2Go or Amazon SES and a key
@app.task(queue="maintenance", queueing_lock="poll_email_activity")
def poll_email_activity(timestamp: int) -> dict:
    """Read SMTP2Go's or Amazon SES's delivery, bounce, spam-complaint and
    unsubscribe reports since the last cursor (0.43.0, Amazon SES 0.87.0; a
    previous provider's for a week after a switch): pull only, no webhook."""
    from comms import delivery, email_backup, usage

    try:  # D-EMAIL-BACKUP: is a failing Amazon SES answering again?
        email_backup.probe()
    except Exception as exc:  # the rest still runs
        logger.warning("email_backup.probe_failed", extra={"exc_type": type(exc).__name__})
    # The email usage counter (0.87.0, every provider): tells the board once
    # per period at 80% and 100% of a limit; never stops or delays email.
    try:
        usage.check()
    except Exception as exc:  # the reports are still read
        logger.warning("usage.check_failed", extra={"exc_type": type(exc).__name__})
    if not delivery.active():
        return {"state": "off"}
    return delivery.pull()


@app.task(queue="email", retry=EMAIL_RETRY)
def send_arc_decision_email(decision_id: int) -> int:
    """Tell the applicant an ARC decision is ready (once per address: a
    retry never emails an address that already got it)."""
    from arc.notify import send_decision_email

    return send_decision_email(decision_id)


@app.task(queue="email", retry=EMAIL_RETRY, pass_context=True)
def send_arc_appeal_email(context, request_id: int) -> int:
    """Tell the board members who may decide it that an owner appealed (once
    per address; what a digest already holds is not collected twice)."""
    from arc.appeals import send_board_email
    from core.email import mail_tried

    with mail_tried(again=bool(context.job.attempts)):
        return send_board_email(request_id)


@app.task(queue="email", retry=EMAIL_RETRY, pass_context=True)
def send_arc_review_email(context, request_id: int) -> int:
    """Tell the reviewers that a request waits for their vote (once per person and round)."""
    from arc.review_emails import send_started
    from core.email import mail_tried

    with mail_tried(again=bool(context.job.attempts)):
        return send_started(request_id)


@app.task(queue="email", retry=EMAIL_RETRY, pass_context=True)
def send_arc_deemed_email(context, decision_id: int) -> int:
    """Tell the reviewers and the board that a request was approved by the deadline."""
    from arc.review_emails import send_deemed
    from core.email import mail_tried

    with mail_tried(again=bool(context.job.attempts)):
        return send_deemed(decision_id)


@app.task(queue="email", retry=EMAIL_RETRY)
def send_violation_email(violation_id: int, event: str, address: str, hearing: str = "") -> None:
    """A hearing or decision email the mail service did not take when the step was made
    (#765): one job for each owner (``address``: its keyed hash), while the step stands."""
    from compliance.services import email_owner_again

    if not email_owner_again(violation_id, event, address, hearing):
        raise EmailUnavailable("the violation email was not taken")


@app.task(queue="email", retry=EMAIL_RETRY, pass_context=True)
def tell_event_changed(context, event_id: int, was: list) -> None:
    """A changed event's new time and place, once for all the changes made in the
    minutes before (#777). ``was``: its time and place before the first of them."""
    from comms import rsvp
    from core.email import mail_tried

    with mail_tried(again=bool(context.job.attempts)) as counts:
        rsvp.tell_changed_since(event_id, was)
    if counts.lost:  # nobody has it
        raise EmailUnavailable("the event's change could not be emailed")


# Send pressed on a mailing (owner 2026-12-04): the letters go from here, one
# by one, while the page follows. Tried again when the service could not be
# reached (about 25 s, 2 min, 10 min and 52 min later); each try carries on
# from the letters the service already accepted (comms/service_send.py).
def _send_retry() -> RetryStrategy:
    from comms.service_send import MAX_ATTEMPTS, SendInterrupted

    return RetryStrategy(
        max_attempts=MAX_ATTEMPTS, exponential_wait=5, retry_exceptions={SendInterrupted}
    )


@app.task(queue="email", retry=_send_retry(), pass_context=True)
def send_print_mail(context, send_id: int) -> dict:
    """Send one pressed Send's letters through the print-and-mail service."""
    from comms import service_send

    return service_send.run(send_id, attempt=context.job.attempts)


# D178: the held messages a board member chose to send when opening mail.
@app.task(queue="email", queueing_lock="release_held_mail", retry=2)
def release_held_mail(release_id: int) -> dict:
    """Send the chosen held messages, each after its recipient is checked again."""
    from comms import mailhold_release

    return mailhold_release.run(release_id)


@app.periodic(cron="*/10 * * * *")  # a release a stopped worker left unfinished
@app.task(queue="maintenance", queueing_lock="resume_held_mail")
def resume_held_mail(timestamp: int) -> int:
    """Re-queue an unfinished release, then discard held messages kept over
    60 days (``mailhold_release.expire_old``, review 0.85.0 L3)."""
    from comms import mailhold_release
    from core import restored

    # After a restore, what the backup still had as unfinished may have gone already.
    queued = 0 if restored.holding() else mailhold_release.resume_stalled()
    return queued + mailhold_release.expire_old()


@schedule.local("20 9-16 * * *")  # hourly in the daytime (community time)
@app.task(queue="maintenance", queueing_lock="mail_statements")
def mail_statements(timestamp: int) -> str | int:
    """Mail the period's paper statements once its assessment is posted, if the
    board turned that on (D-STATEMENT-AUTO)."""
    from comms import statement_autosend
    from core import environment

    if environment.paused("mail_statements"):  # the test box (D132)
        return 0
    return statement_autosend.run()


@schedule.local("41 9 * * 1-5")  # working days (community time)
@app.task(queue="maintenance", queueing_lock="owner_notices")
def owner_notices(timestamp: int) -> int:
    """The standard budget and board meeting notices, only while the board's
    standing approval is in force (D-NOTICE-AUTO)."""
    from comms import notice_auto
    from core import environment

    if environment.paused("owner_notices"):  # the test box (D132)
        return 0
    return notice_auto.run()


@app.periodic(cron="*/5 * * * *")  # every 5 minutes: a send a stopped worker left
@app.task(queue="maintenance", queueing_lock="resume_print_mail_sends")
def resume_print_mail_sends(timestamp: int) -> int:
    """Queue again the print-and-mail sends a stopped worker left unfinished."""
    from comms import service_send
    from core import restored

    if restored.holding():  # after a restore: a letter the backup had as unsent may be mailed
        return 0
    return service_send.resume_stalled()


@schedule.local("25 7 * * *")  # each morning (community time) (owner 2026-12-07)
@app.task(queue="email", queueing_lock="owner_comm_reminders", retry=2)
def owner_comm_reminders(timestamp: int) -> int:
    """Owner notices whose paper letters are not marked mailed: remind the
    board on day 3 after they went out, then every 3 days, at most 3; a
    meeting notice also warns before its notice rule is missed
    (comms.owner_comms)."""
    from comms import owner_comms
    from core import environment

    if environment.paused("owner_comm_reminders"):  # the test box (D132)
        return 0
    return owner_comms.send_reminders()


@schedule.local("43 6 * * *")  # daily (community time)
@app.task(queue="maintenance", queueing_lock="reconcile_sends")
def reconcile_sends(timestamp: int) -> int:
    """Sends and deliveries (0.109.0, D-SENDS): count the last week's sends
    still unconfirmed by their service or refused, in the audit log."""
    from comms import drafts, sends, sent_detail

    sent_detail.purge()  # D-SENT-LIST: subjects are kept for a limited time
    drafts.purge()  # D-DRAFTS: words nobody came back to
    counts = sends.reconcile()
    return counts["unconfirmed"] + counts["failed"]


@app.periodic(cron="*/15 * * * *")  # every fifteen minutes
@app.task(queue="maintenance", queueing_lock="after_commit_sends")
def after_commit_sends(timestamp: int) -> int:
    """D-SENDREC: try again the voting notices and statement letters whose
    send after a commit did not happen (comms/after_commit.py), the account
    recovery alerts among them, and the board notices that have not gone yet
    (comms/board_notice.py, catch-up #290)."""
    from comms import after_commit, board_notice
    from core import restored

    # After a restore the owners' sends wait; the board's own notices still go.
    owners = 0 if restored.holding() else after_commit.sweep()
    return owners + board_notice.sweep()
