"""Releases that install by themselves at night on the live site (D-AUTO-RELEASE, step 19
of the owner's automation list, 2026-12-24).

Off until the board approves it on Automations (``operations.standing``, kind
``overnight_install``) and ends with that approval. Not the test systems' switch
(``core.auto_install``), which takes every release at once.

* ``plan`` (worker, every ten minutes) puts the newest release down for tonight, as
  Install tonight does, once ``why_not`` finds nothing against it: it ran without a problem
  on the test site for the board's number of days, no release on the way needs a step from
  a person, and nobody holds updates. The board and the system administrators are told
  hours before, and it takes the release back when something changes.
* ``decide`` (the server's agent asks just before it installs, ``manage.py
  overnight_install_check``) looks at everything again, and that a backup finished in the
  last hours and nobody is using the portal. It waits ten minutes at a time until the night
  is over, never into the day. The agent installs only on its plain yes.
* A release is tried once. After a failure, or when somebody canceled it, a person installs it.

The web server gains no power by this: it only writes the request Install now writes, and the
agent installs nothing but a release tag on main.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import policy

KIND = "overnight_install"
HOLD = "system.hold_updates"
NOTICE = datetime.timedelta(hours=6)  # people are told at least this long before
NIGHT = datetime.timedelta(hours=2)  # from UPDATE_NIGHTLY_HOUR
AGAIN = datetime.timedelta(minutes=10)
BACKUP_AGE = datetime.timedelta(hours=6)
CHECK_AGE = datetime.timedelta(hours=2)
WAITING = ("scheduled", "requested")  # not started yet
# What passes by itself: the server busy with a long task (a backup, say), one update check
# or one report from the test site that failed. What is planned stays, and waits at night.
PASSING = ("agent", "check", "report")


def approval():
    """The board's approval in force, or None. Never on a test system."""
    from core import environment
    from operations import standing

    if settings.DEPLOYMENT_STAGE != "production" or environment.is_test():
        return None
    return standing.in_force(KIND)


def not_ready() -> str:
    """Why the board can't turn it on yet, or ""."""
    from core import environment, testcopy

    if settings.DEPLOYMENT_STAGE != "production" or environment.is_test():
        return (
            "This is for the live site. A test system has its own switch under System "
            "administration, Updates."
        )
    if not testcopy.connected():
        return (
            "The live site can't see yet how releases run on the test site. A system "
            "administrator connects it under System administration, Test box."
        )
    return ""


def check_limits(limits: dict) -> None:
    from operations.standing import StandingError

    if limits["test_days"] > 60:
        raise StandingError("Days on the test site: enter 60 or fewer.")


def loosens(old: dict, new: dict) -> bool:
    return new["test_days"] < old["test_days"]


def _same(a: str, b: str) -> bool:
    """Two short hashes of one commit; they can differ in length."""
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def why_not(status, days: int, now, *, asking: bool = False) -> tuple[str, str]:
    """(code, words) of what stands against the release on offer, or ("", "").
    ``asking``: the server's agent itself wants to know, so it is there."""
    from core import testcopy, update_notes
    from core.server_task_views import release_is_older

    if status.hold_at:
        return "held", "updates are on hold"
    seen = status.agent_seen_at
    if not asking and (not seen or now - seen > datetime.timedelta(minutes=5)):
        return "agent", "the server's update agent is not answering"
    if status.check_error or not status.checked_at or now - status.checked_at > CHECK_AGE:
        return "check", "the last check for updates did not work"
    review = update_notes.review(status)
    if not review.latest or release_is_older(review.latest, review.installed):
        return "older", "the newest release is not newer than the one running"
    if status.branch != "main" or (status.preview or {}).get("running_tag"):
        return "branch", "the portal runs something other than a release"
    if _same(status.auto_install_commit, status.latest_commit):
        return "tried", "it was tried or canceled before, so a person installs it"
    if review.latest.split(".")[0] != review.installed.split(".")[0]:
        return "major", "it is a major release, which a person installs"
    if not review.available or not all(r.notes.strip() for r in review.releases):
        return "notes", "its release notes are not all here yet"
    if review.actions:
        return "steps", "it needs a step from a person (see its release notes)"
    return testcopy.clean_refusal(review.latest, days, now=now)


def _take_back(status, code: str, words: str) -> None:
    """A release put down for tonight, not started: nothing is installed."""
    # The newest may be another than the one that was planned.
    version = status.latest_version if _same(status.overnight_commit, status.latest_commit) else ""
    status.state = "idle"
    status.scheduled_for = None
    status.state_changed_at = timezone.now()
    status.overnight_commit = ""
    status.overnight_note = (
        f"{f'Version {version}' if version else 'The version planned'} was not installed: {words}."
    )[:300]
    status.save(
        update_fields=[
            "state",
            "scheduled_for",
            "state_changed_at",
            "overnight_commit",
            "overnight_note",
        ]
    )
    record_event(
        "system.overnight_stopped", actor=None, metadata={"version": version, "reason": code}
    )


def _locked():
    from core.models import UpdateStatus

    UpdateStatus.get()
    return UpdateStatus.objects.select_for_update(of=("self",)).get(pk=1)


def _may_plan(status, on, now) -> bool:
    from core.views import next_update_window

    return (
        bool(status.behind)
        and status.state not in (*WAITING, "running")
        and next_update_window(now) - now >= NOTICE
        and not why_not(status, on.limits["test_days"], now)[0]
    )


def plan(now=None) -> str:
    """What it did: "planned", "stopped" or ""."""
    from core.models import UpdateStatus
    from core.views import next_update_window

    now = now or timezone.now()
    on = approval()
    with transaction.atomic():
        status = _locked()
        if status.overnight_commit and status.state in WAITING:
            if status.state == "requested":
                return ""  # the server has taken it up: decide() answers it
            if on is None:
                code, words = "off", "the board turned overnight installs off"
            elif not _same(status.overnight_commit, status.latest_commit):
                code, words = "newer", "a newer release came out"
            else:
                code, words = why_not(status, on.limits["test_days"], now)
            if code and code not in PASSING:
                _take_back(status, code, words)
                return "stopped"
            return ""
        if on is None or not _may_plan(status, on, now):
            return ""
    # People are told first: a release nobody could be told about is never put down, also
    # when the worker stops in between.
    at, commit = next_update_window(now), status.latest_commit
    if not _tell(status, at):
        UpdateStatus.objects.filter(pk=1).update(
            overnight_note=f"Version {status.latest_version} was not planned: nobody could be "
            "told by email beforehand."
        )
        return ""
    with transaction.atomic():
        status = _locked()
        on = approval()
        if on is None or status.latest_commit != commit or not _may_plan(status, on, now):
            return ""
        status.state = "scheduled"
        status.scheduled_for = at
        status.state_changed_at = now
        status.requested_by = None
        status.auto_requested = False
        status.message = ""
        status.overnight_commit = commit
        status.overnight_note = ""
        status.save()
        record_event(
            "system.overnight_planned",
            actor=None,
            metadata={"version": status.latest_version, "at": at.isoformat(timespec="minutes")},
        )
    return "planned"


def _tell(status, at) -> int:
    from django.urls import reverse

    from core import task_mail
    from core.site_name import short_name

    at = timezone.localtime(at)
    base = settings.PORTAL_BASE_URL
    lines = [
        f"Version {status.latest_version} of the portal installs by itself at "
        f"{at:%-I:%M %p} on {at:%A, %B %-d}, as the board approved. It ran on the test site "
        "without a problem and needs no step from anyone.",
        "",
        "It installs only after a fresh backup and while nobody is using the portal. The portal "
        "is away for a few seconds.",
        "",
        "To stop it, press Hold updates on System administration, Updates:",
        f"{base}{reverse('sysadmin_area', args=['updates'])}",
    ]
    if status.overnight_note:
        lines += ["", f"Last time: {status.overnight_note}"]
    return task_mail._send(
        [*task_mail._board(), *task_mail._sysadmins()],
        f"[{short_name()}] Version {status.latest_version} installs tonight",
        "\n".join(lines),
    )


def _night_of(now) -> tuple[datetime.datetime, datetime.datetime]:
    start = timezone.localtime(now).replace(
        hour=settings.UPDATE_NIGHTLY_HOUR, minute=0, second=0, microsecond=0
    )
    return start, start + NIGHT


def _backup_wait(now) -> str:
    """Why the backup is not fresh enough, or "". Asks for one."""
    from core import backup_schedule, offsite
    from core.models import Heartbeat, HostTask

    if backup_schedule.restore_active():
        return "a restore from a backup is under way"
    beats = dict(Heartbeat.objects.filter(name__startswith="backup_").values_list("name", "at"))
    needed = ["backup_local", *(["backup_offsite"] if offsite.configured() else [])]
    if all(beats.get(n) and now - beats[n] <= BACKUP_AGE for n in needed):
        return ""
    asked = HostTask.objects.filter(
        kind=HostTask.Kind.BACKUP, requested_at__gte=now - BACKUP_AGE
    ).values_list("state", flat=True)
    # Once more after one that failed, never a row of them.
    if len(asked) < 2 and all(state in ("failed", "refused") for state in asked):
        backup_schedule._request(HostTask.Kind.BACKUP)
    return "no backup finished in the hours before"


def _in_use(now) -> str:
    from core import busy

    if not settings.PRESENCE_RECORDING:
        return "the portal can't tell whether somebody is using it"
    if busy.current(None, now).active:
        return "somebody was using the portal"
    return ""


def decide(commit: str, version: str, now=None) -> bool:
    """The agent asks: install ``version`` at ``commit`` now? Yes leaves the request as it
    is; anything else puts it off within the night, or takes it back."""
    now = now or timezone.now()
    on = approval()
    with transaction.atomic():
        status = _locked()
        if status.state != "requested" or not status.overnight_commit:
            return False  # held, canceled, or a person asked meanwhile: not ours
        if on is None:
            code, words = "off", "the board turned overnight installs off"
        elif not _same(status.overnight_commit, commit) or version != status.latest_version:
            code, words = "newer", "a newer release came out"
        else:
            code, words = why_not(status, on.limits["test_days"], now, asking=True)
        start, end = _night_of(now)
        if not start <= now < end:
            code, words = "late", "the server did not get to it during the night"
        if code and code not in PASSING:
            _take_back(status, code, words)
            return False
        waits = [(code, words)] if code else []
        waits += [("backup", _backup_wait(now)), ("in_use", _in_use(now))]
        for wait_code, wait in waits:
            if not wait:
                continue
            if now + AGAIN >= end:
                _take_back(status, wait_code, wait)
            else:
                status.state = "scheduled"
                status.scheduled_for = now + AGAIN
                status.state_changed_at = now
                status.save(update_fields=["state", "scheduled_for", "state_changed_at"])
            return False
        return True


# --- Holding updates ------------------------------------------------------------------------


def set_hold(actor, on: bool, *, reason: str = "", request=None) -> None:
    """A board member or a system administrator holds the portal's own installs at once,
    or lets them go on. A person can still install a release while they are held."""
    policy.require(actor, HOLD, request=request)
    reason = " ".join((reason or "").split())[:200]
    with transaction.atomic():
        status = _locked()
        if bool(status.hold_at) == on:
            return
        status.hold_at = timezone.now() if on else None
        status.hold_by = actor if on else None
        status.hold_reason = reason if on else ""
        status.save(update_fields=["hold_at", "hold_by", "hold_reason"])
        if on and status.overnight_commit and status.state in WAITING:
            _take_back(status, "held", "updates are on hold")
        record_event("system.updates_held", actor=actor, request=request, metadata={"on": on})


# --- What the pages show ----------------------------------------------------------------------


def panel(user, now=None) -> dict | None:
    """The box on Automations and on System administration, Updates; None while it is
    off and nothing is held."""
    from core.models import UpdateStatus

    now = now or timezone.now()
    on = approval()
    status = UpdateStatus.objects.select_related("hold_by__person").filter(pk=1).first()
    if status is None or (on is None and not status.hold_at):
        return None
    ours = bool(status.overnight_commit) and status.state in WAITING
    why = ""
    if on is not None and status.behind and not ours and status.state != "running":
        if status.state in WAITING:
            why = "a person already asked for it"
        else:
            why = why_not(status, on.limits["test_days"], now)[1]
    return {
        "on": on is not None,
        "status": status,
        "planned": status.scheduled_for if ours else None,
        "why": why,
        "can_hold": policy.can(user, HOLD),
    }


def recent() -> list[tuple]:
    """For Automations: the last installs the portal did itself, newest first."""
    from core.models import OpsEvent

    rows = OpsEvent.objects.filter(kind="updates", key="overnight")[:5]
    return [(r.at, r.message, "") for r in rows]
