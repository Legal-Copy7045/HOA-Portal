"""Routine update emails, sent at once or held for a weekly digest according
to each person's choice (Milestone 4). Legal and security notices (meeting
notices, violation notices, invitations, resets, health alerts) do not come
through here: they are always sent at once."""

from __future__ import annotations

import datetime
import hashlib
import re

from django.conf import settings
from django.core.mail import EmailMessage, send_mail
from django.db import transaction

from core.scoping import system_access
from core.site_name import short_name


def _wants_digest(emails: set[str]) -> dict[str, object]:
    """email -> User, for active logins who chose the weekly digest."""
    from accounts.models import User
    from community.models import ContactProfile

    with system_access("digest preferences"):
        digest_people = set(
            ContactProfile.objects.filter(weekly_digest=True).values_list("person_id", flat=True)
        )
        users = User.objects.filter(email__in=list(emails), is_active=True).select_related("person")
        return {
            u.email: u
            for u in users
            if getattr(u, "person", None) is not None and u.person.pk in digest_people
        }


# Board and staff notification emails start with this (D64), so board work
# never reads like mail about the person's own home. Personal emails
# (statements, notices to owners, receipts, sign-in mail) never carry it.
BOARD_PREFIX = "[Board] "


def board_subject(subject: str) -> str:
    """ "[Board] <subject>": the site-name prefix gives way to it (the sender
    already names the portal), and it is never added twice."""
    subject = subject.strip()
    if subject.startswith(BOARD_PREFIX):
        return subject
    site = f"[{short_name()}]"
    if subject.startswith(site):
        subject = subject[len(site) :].strip()
    return BOARD_PREFIX + subject


# --- The board digest (D133) -------------------------------------------------
# A board or staff member may choose "Daily digest" or "Weekly digest" for
# board emails (My profile). Those emails are collected as BoardDigestItem
# rows (area, subject line and link: never the text) and delivered as one
# branded email by comms.board_digest. Urgent mail and owner-facing personal
# mail never wait.
URGENT_DAYS = 2
_URGENT_WORDS = re.compile(
    r"unusual|security|incident|backup|stripe key|key change|api key|credential|host alert|"
    r"failed|failure|recovery|reset code|locked|sysadmin|do not match|alert",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"']+")


def is_urgent(*, urgent: bool = False, due=None, subject: str = "") -> bool:
    """Never digested: a service said so, something due within 2 days or
    overdue, or a security alert (unusual activity, key changes, host
    alerts, failed jobs or backups, incidents)."""
    if urgent:
        return True
    if due is not None:
        from django.utils import timezone

        from community import site_time

        due_day = due.date() if isinstance(due, datetime.datetime) else due
        today = timezone.localdate(timezone=site_time.zone())
        if due_day <= today + datetime.timedelta(days=URGENT_DAYS):
            return True
    return bool(_URGENT_WORDS.search(subject))


def board_digest_modes(emails) -> dict[str, tuple[object, str]]:
    """email -> (User, "daily" | "weekly") for active logins that chose a
    digest for board emails."""
    from accounts.models import User
    from community.models import ContactProfile

    emails = {e for e in emails if e}
    if not emails:
        return {}
    with system_access("board digest preferences"):
        chosen = dict(
            ContactProfile.objects.exclude(board_email_mode="now").values_list(
                "person_id", "board_email_mode"
            )
        )
        if not chosen:
            return {}
        users = User.objects.filter(email__in=list(emails), is_active=True).select_related("person")
        return {
            u.email: (u, chosen[u.person.pk])
            for u in users
            if getattr(u, "person", None) is not None and u.person.pk in chosen
        }


def hold_for_board_digest(
    emails,
    *,
    subject: str,
    body: str = "",
    link: str = "",
    area: str = "",
    urgent=False,
    due=None,
    reminder: str = "",
) -> set[str]:
    """Collect this board email for those who chose a digest; returns the
    addresses it was held for (the caller sends to everyone else).
    ``reminder``: its ``core.reminders`` reference, asked again when the digest goes."""
    if is_urgent(urgent=urgent, due=due, subject=subject):
        return set()
    modes = board_digest_modes(emails)
    if not modes:
        return set()
    from comms.models import BoardDigestItem

    if not link:
        found = _URL.search(body or "")
        link = found.group(0).rstrip(".,)") if found else settings.PORTAL_BASE_URL + "/my-items/"
    title = subject.removeprefix(BOARD_PREFIX).removeprefix(f"[{short_name()}]").strip()
    with system_access("board digest hold"):
        for user, _mode in modes.values():
            line = {
                "user": user,
                "subject": title[:200],
                "link": link[:500],
                "reminder": reminder,
            }
            if not _said_before("digest", user.pk, title, link, body):
                BoardDigestItem.objects.create(area=(area or "Other")[:60], **line)
    return set(modes)


SAME_NOTICE = datetime.timedelta(hours=36)  # a notice tried again, also the next morning


def _said_before(
    how: str, who: int | str, subject: str, link: str, body: str, about: str = ""
) -> bool:
    """A notice tried again whose digest line ("digest") or phone notification ("push")
    went with an earlier try (#592); the first try is noted here, because a sent digest
    keeps no lines. By its words too: two turns of one activity are two notices."""
    from django.core.cache import cache

    from core.email import may_be_again, said_about

    if not may_be_again():
        return False
    # What it is about, too: the next round of one request can say the same words.
    said = "\n".join([about or said_about(), subject, link, body, str(who)])
    key = f"notice-said:{how}:{hashlib.sha256(said.encode()).hexdigest()}"
    return not cache.add(key, 1, timeout=int(SAME_NOTICE.total_seconds()))


def mail_board(
    emails,
    *,
    subject: str,
    body: str,
    fail_silently: bool = True,
    urgent: bool = False,
    due=None,
    area: str = "",
    audience=None,
    buttons: dict[str, str] | None = None,
    reminder: str = "",
) -> int:
    """Send a board or staff notification now, one message per address (the
    worker's tasks, which run outside a request). Returns how many went.
    Members who chose a digest get it collected instead unless it is urgent
    (``urgent``, ``due`` within 2 days, or a security alert). ``audience``:
    everyone it was meant for, when the caller already held some for a digest.
    ``buttons``: a link in the text -> what its button says. ``reminder``: its
    ``core.reminders`` reference, kept with a digest's line (the caller has just asked)."""
    from core.email import BOARD, mail_audience, mail_kind

    emails = {e for e in emails if e}
    audience = set(emails) | set(audience or ())
    emails -= hold_for_board_digest(
        emails,
        subject=subject,
        body=body,
        area=area,
        urgent=urgent,
        due=due,
        reminder=reminder,
    )
    sent = 0
    with mail_kind(BOARD), mail_audience(audience):
        for address in sorted(emails):
            if buttons:
                message = EmailMessage(board_subject(subject), body, None, [address])
                message.portal_buttons = buttons
                sent += message.send(fail_silently=fail_silently)
                continue
            sent += send_mail(
                board_subject(subject), body, None, [address], fail_silently=fail_silently
            )
    return sent


def send_update(
    emails,
    *,
    subject: str,
    body: str,
    link: str,
    board: bool = False,
    urgent: bool = False,
    due=None,
    area: str = "",
    reply_to: dict[str, str] | None = None,
    about: tuple[str, int] | None = None,
    buttons: dict[str, str] | None = None,
    time_bound: bool = False,
    reminder: str = "",
) -> None:
    """Send now, after the current transaction commits, or hold for the digest.
    ``buttons``: the words of a link's button in the HTML part (url ->
    words; ``core.email_html``), e.g. "Review the plans and respond".
    ``board``: a board or staff notification ("[Board] ", D64); those held
    for a board digest (D133) are collected unless urgent. ``reply_to``:
    address -> that person's own reply address (``board+<code>@``, the
    association inbox, 0.70.0); ``about``: ``core.email.mail_about``'s area
    and id, so a reply finds its item by the email's message ID.
    ``time_bound``: about today or the next days (a shift, a request for
    help), so it never waits for the weekly summary.
    ``reminder``: a reminder's reference (``core.reminders.ref``): it goes only while it is
    still needed, asked now, again after the commit, and again when a digest goes."""
    from core import reminders

    if not reminders.still(reminder):
        return
    if board:
        subject = board_subject(subject)
    emails = {e for e in emails if e}
    if not emails:
        return
    audience = set(emails) if board else set()
    if board:
        emails -= hold_for_board_digest(
            emails,
            subject=subject,
            body=body,
            link=link,
            area=area,
            urgent=urgent,
            due=due,
            reminder=reminder,
        )
        if not emails:
            return
    from comms.models import DigestItem

    # Board and staff mail has its own digest and urgency rules (D133), checked
    # above: a weekly summary of updates never delays it.
    record = ":".join(str(x) for x in about) if about else ""
    digest = {} if board or time_bound else _wants_digest(emails)
    for user in digest.values():
        line = {
            "user": user,
            "subject": subject[:200],
            "link": link[:500],
            "reminder": reminder,
        }
        if not _said_before("digest", user.pk, subject, link, body, record):
            DigestItem.objects.create(**line)
    now = [e for e in sorted(emails) if e not in digest]

    reply_to = dict(reply_to or {})

    def go():
        import contextlib

        from core.email import mail_about, mail_audience

        if not reminders.still(reminder):
            return  # answered while this was being saved
        block = mail_about(*about) if about else contextlib.nullcontext()
        with block, mail_audience(audience):
            for email in now:
                if email in reply_to or buttons:
                    message = EmailMessage(
                        subject,
                        body,
                        None,
                        [email],
                        reply_to=[reply_to[email]] if email in reply_to else None,
                    )
                    if buttons:
                        message.portal_buttons = dict(buttons)
                    message.send(fail_silently=True)
                else:
                    send_mail(subject, body, None, [email], fail_silently=True)

    transaction.on_commit(go)
    # Each person by themselves: who is told can differ between two tries.
    new = [e for e in now if not _said_before("push", e, subject, link, body, record)]
    if new:
        _push(new, subject=subject, link=link, reminder=reminder)


def wants_weekly_digest(user) -> bool:
    """This login's person chose the weekly digest for routine updates."""
    return bool(user.email) and user.email in _wants_digest({user.email})


def hold_for_weekly_digest(user, *, subject: str, link: str) -> None:
    """Hold one routine update (subject line and link only) for this login's
    weekly digest."""
    from comms.models import DigestItem

    DigestItem.objects.create(user=user, subject=subject[:200], link=link[:500])


def _push(emails, *, subject: str, link: str, reminder: str = "") -> None:
    """Also notify the installed app of people who get updates at once.
    The subject lines used here carry no personal data (they travel in clear
    in email too); the push holds that title and the page's path only."""
    from comms import push

    if not emails or not push.available():
        return
    from accounts.models import User

    users = User.objects.filter(email__in=list(emails), is_active=True)
    if subject.startswith(BOARD_PREFIX):
        # D164: no board subject on the phone of someone the guard holds back.
        from core import elevation

        user_ids = [u.pk for u in users if not elevation.mail_held(u)]
    else:
        user_ids = users.values_list("pk", flat=True)
    title = subject.removeprefix(f"[{short_name()}]").strip()
    push.queue_for_users(user_ids, title=title, link=link, reminder=reminder)


def send_now(
    emails,
    *,
    subject: str,
    body: str,
    board: bool = False,
    urgent: bool = False,
    due=None,
    area: str = "",
    about: tuple[str, int] | None = None,
    reminder: str = "",
) -> None:
    """Account notices that must not wait for a weekly digest: sent after the
    current transaction commits. ``board``: a board or staff notification;
    a member on a board digest (D133) has it collected unless it is urgent.
    ``about``: ``core.email.mail_about``'s area and id. ``reminder``: as in ``send_update``."""
    from core import reminders

    if not reminders.still(reminder):
        return
    if board:
        subject = board_subject(subject)
    emails = {e for e in emails if e}
    audience = set(emails) if board else set()
    if board and emails:
        emails -= hold_for_board_digest(
            emails,
            subject=subject,
            body=body,
            area=area,
            urgent=urgent,
            due=due,
            reminder=reminder,
        )
    emails = sorted(emails)
    import contextlib

    from core.email import (
        is_private_mail,
        is_signin_mail,
        mail_about,
        mail_audience,
        private_mail,
        signin_mail,
    )

    # Kept for the send after the commit (EXP-005, D-SENT-LIST).
    signin, private = is_signin_mail(), is_private_mail()

    def go():
        if not reminders.still(reminder):
            return
        block = mail_about(*about) if about else contextlib.nullcontext()
        with block, signin_mail(signin), private_mail(private), mail_audience(audience):
            for email in emails:
                send_mail(subject, body, None, [email], fail_silently=True)

    if emails:
        transaction.on_commit(go)


# Detail pages a routine update links to, and how to check that the person
# can still open one (each through that area's own scoping). A weekly digest
# only lists updates the person can still see (D44).
def _thread_subject(kind):
    def check(user, pk):
        from django.http import Http404

        from comms import threads

        try:
            threads.subject_for(kind, pk, user)
        except Http404:
            return False
        return True

    return check


def _scoped(model_path):
    def check(user, pk):
        from django.apps import apps

        model = apps.get_model(model_path)
        return model.objects.for_user(user).filter(pk=pk).exists()

    return check


def _survey(user, pk):
    from governance import surveys
    from governance.models import Survey

    survey = Survey.objects.filter(pk=pk).first()
    return survey is not None and surveys.can_view(survey, user)


def _event(user, pk):
    from comms.models import Event
    from core import policy

    return policy.can(user, "calendar.view") and Event.objects.for_user(user).filter(pk=pk).exists()


VISIBILITY = {
    "request_detail": _thread_subject("request"),
    "arc_detail": _thread_subject("arc"),
    "violation_detail": _thread_subject("violation"),
    "work_order_detail": _thread_subject("work_order"),
    "committee_topic_detail": _thread_subject("committee_topic"),
    "committee_conversation": _thread_subject("committee_mail"),
    "signoff_detail": _scoped("arc.SignoffRequest"),
    "reservation_detail": _scoped("community.Reservation"),
    "event_detail": _event,
    "survey_detail": _survey,
}


def still_visible(user, link: str) -> bool:
    """Can ``user`` still open the page this held update links to? False
    when their access has ended (no role left), the area is switched off,
    the page is gone, or the record is out of their scope now."""
    from urllib.parse import urlsplit

    from django.urls import Resolver404, resolve

    from core import features, policy

    if not user.is_active or not policy.roles_for(user).groups:
        return False
    path = urlsplit(link).path or "/"
    try:
        match = resolve(path)
    except Resolver404:
        return False
    if not features.path_enabled(path):
        return False
    check = VISIBILITY.get(match.url_name or "")
    pk = match.kwargs.get("pk")
    if check is None or pk is None:
        return True  # a page without a record of its own: checked when opened
    return bool(check(user, int(pk)))


def send_digests(until: datetime.datetime | None = None) -> int:
    """One email per person with updates held since their last digest, sent
    only when there is something new they can still open. Held updates they
    can no longer see (access ended, record out of scope), and reminders of
    something done since (``core.reminders``), are dropped
    without an email; nobody gets an empty summary. One refused address never
    stops the others: its updates stay, and it raises after the loop. ``until``: only updates
    from before then, so a later try of the same week writes to nobody twice."""
    from comms.models import DigestItem
    from core import reminders

    sent = failures = 0
    with system_access("weekly digest"):
        waiting = DigestItem.objects.all()
        if until is not None:
            waiting = waiting.filter(created_at__lte=until)
        for user_id in set(waiting.values_list("user_id", flat=True)):
            items = list(waiting.filter(user_id=user_id).select_related("user"))
            if not items:
                continue
            user = items[0].user
            visible = [
                i
                for i in items
                if still_visible(user, i.link) and reminders.still(i.reminder, user)
            ]
            if visible:
                lines = "\n".join(f"- {i.subject}\n  {i.link}" for i in visible)
                count = f"{len(visible)} update{'s' if len(visible) != 1 else ''}"
                body = (
                    f"Here is what happened this week at {settings.SITE_NAME} "
                    f"({count}):\n\n{lines}\n\n"
                    "If you would rather get one email for each update, change it in My "
                    "profile.\n\n"
                    f"-- \n{settings.SITE_NAME}"
                )
                from core.email import DIGEST, mail_kind

                try:
                    with mail_kind(DIGEST):
                        send_mail(f"[{short_name()}] Your weekly summary", body, None, [user.email])
                except Exception:
                    failures += 1
                    continue
                sent += 1
            DigestItem.objects.filter(pk__in=[i.pk for i in items]).delete()
    if failures:
        raise RuntimeError(f"{failures} weekly summary email(s) failed; they will be retried")
    return sent


def held_count(user) -> int:
    from comms.models import DigestItem

    return DigestItem.objects.filter(user=user).count()
