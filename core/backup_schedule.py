"""Backup schedule and retention (D118, items 6 of the owner's list).

All set in the browser (Server tasks -> Backup schedule; the set-up wizard's
server step shows it): a daily time or off, and how many daily, weekly and
monthly backups to keep, for the server's own copies and the off-site copies
separately. The portal asks for the backup itself (``run_scheduled``, every
five minutes on the maintenance queue) and, after each finished backup, for a
"Remove old backups" server task, so the one agent that already runs backups
does the work. What is removed is decided here, never on the server:

* ``plan`` keeps the newest backup of each of the last N days, N weeks and
  N months, and always the newest backup of all, any safety backup (marked
  kept), and every backup made while a legal hold is active.
* nothing is pruned while a restore is waiting or running.
* the off-site bucket's own lock (D31) may refuse a deletion; that is counted
  and left, never forced.

The agent runs ``infra/poc/prune-backups.sh``, which asks
``manage.py backup_prune_plan`` for the stamps to remove and removes only
well-formed ones that exist.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import host_tasks, policy
from core.models import BackupSchedule, HostTask

MAX_KEEP = 400


class ScheduleError(ValueError):
    pass


@dataclass(frozen=True)
class Counts:
    daily: int
    weekly: int
    monthly: int

    def text(self) -> str:
        return f"{self.daily} daily, {self.weekly} weekly, {self.monthly} monthly"


def counts(where: str, schedule: BackupSchedule | None = None) -> Counts:
    s = schedule or BackupSchedule.get()
    if where == "offsite":
        return Counts(s.offsite_daily, s.offsite_weekly, s.offsite_monthly)
    return Counts(s.local_daily, s.local_weekly, s.local_monthly)


def stamp_date(stamp: str) -> datetime.date:
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H%MZ").date()


def plan(
    stamps: list[str],
    keep: Counts,
    *,
    kept_marked: frozenset[str] = frozenset(),
    hold_since: datetime.date | None = None,
) -> tuple[set[str], list[str]]:
    """(stamps to keep, stamps to remove), removal oldest first. ``stamps`` are
    complete backups. The newest is always kept; so are marked safety backups
    and any made on or after ``hold_since`` (the oldest active legal hold)."""
    ordered = sorted(set(stamps), reverse=True)
    if not ordered:
        return set(), []
    keep_set: set[str] = {ordered[0]} | (set(ordered) & set(kept_marked))
    if hold_since is not None:
        keep_set |= {s for s in ordered if stamp_date(s) >= hold_since}
    buckets = (
        (keep.daily, lambda d: d),
        (keep.weekly, lambda d: tuple(d.isocalendar())[:2]),
        (keep.monthly, lambda d: (d.year, d.month)),
    )
    for limit, key in buckets:
        seen: list = []
        for stamp in ordered:  # newest first: the first of each bucket is its newest
            k = key(stamp_date(stamp))
            if k in seen:
                continue
            if len(seen) >= limit:
                break
            seen.append(k)
            keep_set.add(stamp)
    return keep_set, sorted(s for s in ordered if s not in keep_set)


def hold_since() -> datetime.date | None:
    """The date the oldest active legal hold was placed, or None."""
    from documents import retention

    placed = [h.placed_at for h in retention.active_holds()]
    return timezone.localtime(min(placed)).date() if placed else None


def restore_active() -> bool:
    return HostTask.objects.filter(
        kind=HostTask.Kind.RESTORE_BACKUP, state__in=HostTask.ACTIVE
    ).exists()


def plan_for(where: str, stamps: list[str], kept_marked=frozenset()) -> list[str]:
    """What the agent may remove for ``where`` ("local" or "offsite")."""
    if restore_active():
        return []
    _keep, remove = plan(
        stamps, counts(where), kept_marked=frozenset(kept_marked), hold_since=hold_since()
    )
    return remove


# --- Settings ---------------------------------------------------------------------------


def _count(value, label: str, *, minimum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ScheduleError(f"{label}: enter a whole number.") from exc
    if not minimum <= number <= MAX_KEEP:
        raise ScheduleError(f"{label}: enter a number from {minimum} to {MAX_KEEP}.")
    return number


def save(*, mode, run_at, local: tuple, offsite: tuple, actor, request=None) -> BackupSchedule:
    """Save the schedule. Sysadmins (``system.run_task``). At least one daily
    backup is always kept, so the newest days stay restorable."""
    policy.require(actor, "system.run_task")
    if mode not in BackupSchedule.Mode.values:
        raise ScheduleError("Choose every day or off.")
    if not isinstance(run_at, datetime.time):
        raise ScheduleError("Enter the time of day as hours and minutes.")
    values = []
    for where, triple in (("Server", local), ("Off-site", offsite)):
        values.append(
            (
                _count(triple[0], f"{where} daily", minimum=1),
                _count(triple[1], f"{where} weekly", minimum=0),
                _count(triple[2], f"{where} monthly", minimum=0),
            )
        )
    with transaction.atomic():
        s = BackupSchedule.get()
        s.mode, s.run_at = mode, run_at.replace(second=0, microsecond=0)
        (s.local_daily, s.local_weekly, s.local_monthly) = values[0]
        (s.offsite_daily, s.offsite_weekly, s.offsite_monthly) = values[1]
        s.updated_by, s.updated_at = actor, timezone.now()
        s.save()
    record_event(
        "system.backup_schedule_saved",
        actor=actor,
        request=request,
        metadata={
            "mode": mode,
            "run_at": f"{s.run_at:%H:%M}",
            "local": "/".join(map(str, values[0])),
            "offsite": "/".join(map(str, values[1])),
        },
    )
    return s


# --- What the page shows ------------------------------------------------------------------


def next_run(now=None) -> datetime.datetime | None:
    """The next time the portal asks for a scheduled backup (local time)."""
    s = BackupSchedule.get()
    if s.mode != BackupSchedule.Mode.DAILY:
        return None
    now = timezone.localtime(now or timezone.now())
    tz = timezone.get_current_timezone()
    today = timezone.make_aware(datetime.datetime.combine(now.date(), s.run_at), tz)
    if s.last_scheduled_on == now.date() or now >= today + datetime.timedelta(hours=6):
        today += datetime.timedelta(days=1)
        today = timezone.make_aware(datetime.datetime.combine(today.date(), s.run_at), tz)
    return today


def last_backup_task() -> HostTask | None:
    return (
        HostTask.objects.filter(kind=HostTask.Kind.BACKUP, finished_at__isnull=False)
        .order_by("-finished_at")
        .first()
    )


def last_prune_task() -> HostTask | None:
    return (
        HostTask.objects.filter(kind=HostTask.Kind.PRUNE_BACKUPS, finished_at__isnull=False)
        .order_by("-finished_at")
        .first()
    )


def will_keep() -> dict:
    """What the schedule would keep of the backups the server last listed
    (local) and the off-site bucket's last list: stamps kept and removed."""
    from core import backup_points

    out = {}
    inv = backup_points.inventory()
    for where in ("local", "offsite"):
        points = list(inv[where])
        stamps = [p.stamp for p in points]
        kept_marked = frozenset(p.stamp for p in points if p.kept)
        keep, remove = plan(
            stamps,
            counts(where),
            kept_marked=kept_marked,
            hold_since=hold_since(),
        )
        out[where] = {
            "have": len(stamps),
            "keep": sorted(keep, reverse=True),
            "remove": remove,
            "counts": counts(where),
        }
    return out


# --- Running it ----------------------------------------------------------------------------

RECENT = datetime.timedelta(hours=3)


def run_scheduled(now=None) -> str:
    """Worker, every five minutes: ask for the scheduled backup once its time
    has come, and for the pruning after each finished backup. Returns what it
    did ("backup", "prune" or ""). Never raises into the queue."""
    now = now or timezone.now()
    local = timezone.localtime(now)
    s = BackupSchedule.get()
    if HostTask.objects.filter(state__in=HostTask.ACTIVE).exists():
        return ""
    if not host_tasks.agent_ok(now):
        return ""
    # After a finished, successful backup (scheduled or by hand): prune once.
    newest = (
        HostTask.objects.filter(
            kind=HostTask.Kind.BACKUP, state=HostTask.State.SUCCEEDED, id__gt=s.pruned_after_task_id
        )
        .order_by("-id")
        .first()
    )
    if newest is not None:
        BackupSchedule.objects.filter(pk=1).update(pruned_after_task_id=newest.pk)
        if _request(HostTask.Kind.PRUNE_BACKUPS):
            return "prune"
        return ""
    if s.mode != BackupSchedule.Mode.DAILY or s.last_scheduled_on == local.date():
        return ""
    due = timezone.make_aware(
        datetime.datetime.combine(local.date(), s.run_at), timezone.get_current_timezone()
    )
    if now < due or now >= due + datetime.timedelta(hours=6):
        return ""
    BackupSchedule.objects.filter(pk=1).update(last_scheduled_on=local.date())
    done = last_backup_task()
    if done and now - done.finished_at < RECENT:
        return ""  # one just ran (the server's own timer, or by hand)
    return "backup" if _request(HostTask.Kind.BACKUP) else ""


def _request(kind: str) -> bool:
    """A server task asked for by the portal itself (no person): at most one
    at a time, refused quietly when another is active."""
    try:
        with transaction.atomic():
            HostTask.objects.create(kind=kind)
    except Exception:
        return False
    record_event("system.task_requested", actor=None, metadata={"kind": kind})
    return True
