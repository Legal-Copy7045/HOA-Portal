"""Emails about server tasks (decision D98).

Every server task (a backup, the restore drills, the off-site lock check,
host security, the health checks, a reseed, a restart, a restore) and every
portal update emails the person who asked and the sysadmins when it ends,
whether it succeeded or failed: the task's name, the result, the short
summary, how long it took and a link to its page. A restore also goes to the
board, before it starts and when it ends.

The emails carry no log lines (the tail stays on the page) and no addresses
or keys: the summary is the agent's one cleaned line, with anything shaped
like an email address or a long token removed again here. Sending goes
through the portal's normal mail path (``core.email``, the SMTP settings from
Keys and connections); a failure to send is logged by class name and never
fails the task or its audit record.
"""

from __future__ import annotations

import logging
import re

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse

from core.site_name import short_name

logger = logging.getLogger(__name__)

_EMAIL = re.compile(r"[^\s@]+@[^\s@]+")
_TOKEN = re.compile(r"[A-Za-z0-9_+/=-]{32,}")


def safe_summary(text: str) -> str:
    from core.host_tasks import clean

    text = clean(text, 480)
    text = _EMAIL.sub("[address]", text)
    return _TOKEN.sub("[hidden]", text)


def duration_text(start, end) -> str:
    if not start or not end or end < start:
        return "unknown"
    seconds = int((end - start).total_seconds())
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes} min {seconds:02d} s"


def _sysadmins() -> list[str]:
    from core.health import sysadmin_emails

    return sysadmin_emails()


def _board() -> list[str]:
    from community.services import board_emails

    return board_emails()


def _active_email(user) -> str:
    if user is None or not getattr(user, "is_active", False):
        return ""
    return user.email or ""


class NotSent(Exception):
    """The mail service took none of the messages."""


def _send(recipients, subject: str, body: str, *, retry: bool = False) -> int:
    """One message per address. A failure at one address never stops the others;
    with ``retry`` (the caller can send it again later) ``NotSent`` when every one failed."""
    from core.email import BOARD, mail_audience, mail_kind

    sent = failed = 0
    with mail_kind(BOARD), mail_audience(recipients):
        for address in sorted({a for a in recipients if a}):
            try:
                sent += send_mail(subject, body, None, [address], fail_silently=False)
            except Exception as exc:  # the task's result stands either way
                failed += 1
                logger.warning("task_mail.failed", extra={"error": type(exc).__name__})
    if retry and failed and not sent:
        raise NotSent()
    return sent


def _url(name: str) -> str:
    return settings.PORTAL_BASE_URL + reverse(name)


def task_finished(task) -> int:
    """Email the result of one finished server task. Returns how many went."""
    from core.host_tasks import BY_KIND
    from core.models import HostTask

    if task.kind == HostTask.Kind.DR_TEST:
        # D137: the sysadmins and the board, a failure urgent (core.dr_test).
        from core import dr_test
        from core.models import DrTest

        dr = DrTest.objects.filter(task=task).first() or dr_test.record_missing(task)
        return dr_test.notify(dr, retry=True) if dr is not None else 0
    spec = BY_KIND.get(task.kind)
    label = spec.label if spec else "A server task"
    outcome = {
        HostTask.State.SUCCEEDED: "succeeded",
        HostTask.State.FAILED: "failed",
        HostTask.State.REFUSED: "was refused",
    }.get(task.state, task.state)
    restore = task.kind == HostTask.Kind.RESTORE_BACKUP
    # The portal's own scheduled backup and its pruning (D118) email only when
    # they fail, so a working schedule is quiet.
    if (
        task.requested_by_id is None
        and task.requested_by_user_id is None
        and task.kind in (HostTask.Kind.BACKUP, HostTask.Kind.PRUNE_BACKUPS)
        and task.state == HostTask.State.SUCCEEDED
    ):
        return 0
    page = "backup_restore" if restore else "server_tasks"
    if task.kind in (HostTask.Kind.SEND_TEST_COPY, HostTask.Kind.REFRESH_TEST_COPY):
        page = "test_copy"  # D132
    lines = [
        f"{label} {outcome}.",
        "",
        f"Result: {safe_summary(task.summary) or '(no summary)'}",
        f"Took: {duration_text(task.started_at or task.requested_at, task.finished_at)}",
    ]
    if restore and task.backup:
        from core.backup_points import label as point_label

        lines.append(f"Backup point: {point_label(task.backup)}")
    if restore and task.state == HostTask.State.SUCCEEDED:
        lines += [
            "",
            "The portal now holds the data as it was at that backup. Everyone signs in "
            "again. Anything entered after the backup is in the safety backup named in "
            "the result.",
        ]
    production = task.kind == HostTask.Kind.MAKE_PRODUCTION
    if production and task.state == HostTask.State.SUCCEEDED:
        lines += [
            "",
            "This server is now the production site. The pre-launch message hold is on: only "
            "the board and the sysadmins get messages. Next, a board member opens mail to "
            "the community and decides which held messages to send (none, all or some): "
            f"{_url('mail_hold_open')}",
        ]
    elif production:
        lines += ["", "The server put its earlier settings back: it is still the test system."]
    lines += ["", f"Details: {_url(page)}", "", "-- ", settings.SITE_NAME]
    recipients = [_active_email(task.requested_by), *_sysadmins()]
    from core.browser_ops import GUARDED

    # D178: the board hears of the production switch's result too.
    if restore or production or (task.kind in GUARDED and GUARDED[task.kind].approval):
        # The board is told of every guarded server task's result (D136).
        recipients += _board()
    subject = f"[{short_name()}] Server task {outcome}: {label}"
    return _send(recipients, subject, "\n".join(lines), retry=True)


def restore_requested(task) -> int:
    """Before a restore starts: the board and the sysadmins are told who asked,
    which backup point, and what happens (D98)."""
    from core.backup_points import label as point_label

    who = _active_email(task.requested_by) or "a sysadmin"
    body = "\n".join(
        [
            f"{who} asked the server to restore the portal from a backup.",
            "",
            f"Backup point: {point_label(task.backup)}",
            "",
            "Within a minute the server takes a safety backup of the portal as it is now, "
            "stops it, replaces the database and files with that backup, and starts it "
            "again. The portal is unavailable for several minutes, and everyone signs in "
            "again afterwards. You get another email when it has finished.",
            "",
            f"Details: {_url('backup_restore')}",
            "",
            "-- ",
            settings.SITE_NAME,
        ]
    )
    recipients = [_active_email(task.requested_by), *_sysadmins(), *_board()]
    subject = f"[{short_name()}] Restore from a backup requested"
    return _send(recipients, subject, body)


# The update agent's words for a run that stopped without a result
# (infra/poc/portal-agent.sh); System status shows them as a warning.
NOT_RECORDED = "did not record its result"


def update_finished(status) -> int:
    """Email the result of an Install update (System status)."""
    ok = status.state == "succeeded"
    # The agent's clean-up after a run that stopped without a result (0.61.0
    # review BUG-004): the same words as System status, not "failed".
    unknown = not ok and NOT_RECORDED in (status.message or "")
    outcome = "result was not recorded" if unknown else ("succeeded" if ok else "failed")
    lines = [
        f"Installing the portal update: {outcome}."
        if unknown
        else f"Installing the portal update {outcome}.",
        "",
        f"Result: {safe_summary(status.message) or '(no summary)'}",
        f"Took: {duration_text(status.run_started_at, status.state_changed_at)}",
        *(
            [
                "Asked for by: automatic installs on this test system "
                "(System administration, Install new releases automatically)."
                + (" A release that failed is not tried again by itself." if not ok else "")
            ]
            if getattr(status, "auto_requested", False)
            else []
        ),
        *(
            [
                "Installed by the portal itself, as the board approved on Automations."
                + (" It is left to a person now." if not ok else "")
            ]
            if status.overnight_commit
            else []
        ),
        "",
        f"Details: {_url('sysadmin_home')}",
        "",
        "-- ",
        settings.SITE_NAME,
    ]
    recipients = [_active_email(status.requested_by), *_sysadmins()]
    if status.overnight_commit:
        recipients += _board()
    word = "result not recorded" if unknown else ("succeeded" if ok else "failed")
    subject = f"[{short_name()}] Server task {word}: Install update"
    return _send(recipients, subject, "\n".join(lines), retry=True)
