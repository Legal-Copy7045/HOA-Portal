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

Floors (0.48.0 review EXP-001, SEC-004): whatever is saved, ``plan`` never
keeps fewer than :data:`FLOOR` (7 daily, 4 weekly, 3 monthly) nor fewer than
the :data:`KEEP_NEWEST` newest backups, on the server and off-site, and the
page refuses lower numbers. Lowering any count below the defaults
(:data:`DEFAULTS`, 7/4/12) is a two-person change: the sysadmin's save
proposes it, a board member other than the proposer agrees, and it takes
effect after a 48-hour notice any board member may cancel (``core/delayed.py``;
one board member with a fresh second factor completes it in initial setup
mode, D112). ``prune-backups.sh`` applies the same floors on the host by
itself, so neither the web container nor a sysadmin account can have root
remove more.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import host_tasks, policy, restart_window
from core.models import BackupSchedule, HostTask

MAX_KEEP = 400
# Never fewer, at any setting (also in infra/poc/prune-backups.sh: keep both).
KEEP_NEWEST = 7
LOWER_KIND = "backup.retention_lower"
LOWER_DELAY_HOURS = 48
RULE = "server.backups_fewer"  # its approval rule (D181, core.approval_rules)


class ScheduleError(ValueError):
    pass


@dataclass(frozen=True)
class Counts:
    daily: int
    weekly: int
    monthly: int

    def text(self) -> str:
        return f"{self.daily} daily, {self.weekly} weekly, {self.monthly} monthly"


FLOOR = Counts(7, 4, 3)
DEFAULTS = Counts(7, 4, 12)


def floored(keep: Counts) -> Counts:
    return Counts(
        max(keep.daily, FLOOR.daily),
        max(keep.weekly, FLOOR.weekly),
        max(keep.monthly, FLOOR.monthly),
    )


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
    complete backups. The newest :data:`KEEP_NEWEST` are always kept; so are
    marked safety backups and any made on or after ``hold_since`` (the oldest
    active legal hold). Counts below :data:`FLOOR` are raised to it."""
    ordered = sorted(set(stamps), reverse=True)
    if not ordered:
        return set(), []
    keep = floored(keep)
    keep_set: set[str] = set(ordered[:KEEP_NEWEST]) | (set(ordered) & set(kept_marked))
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
    """The date the oldest active legal hold was placed, or None: here or in UTC (the
    backups' stamps), whichever is earlier, so none made since is ever missed."""
    from documents import retention

    placed = [h.placed_at for h in retention.active_holds()]
    if not placed:
        return None
    first = min(placed)
    return min(timezone.localtime(first).date(), first.astimezone(datetime.UTC).date())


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


def unfinished(where: str, stamps: list[str], parts: list[str], kept_marked=frozenset()):
    """The partly removed backups (``parts``) to finish: only what the counts would remove
    had it been whole, so never one a hold covers, a safety backup, or anything as new as
    the newest whole ones (it may still be on its way up)."""
    out = []
    for part in parts:
        if part in plan_for(where, [*stamps, part], kept_marked):
            out.append(part)
    return out


# --- Settings ---------------------------------------------------------------------------


def _count(value, label: str, *, minimum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ScheduleError(f"{label}: enter a whole number.") from exc
    if not minimum <= number <= MAX_KEEP:
        raise ScheduleError(f"{label}: enter a number from {minimum} to {MAX_KEEP}.")
    return number


def _counts(local: tuple, offsite: tuple) -> list[tuple[int, int, int]]:
    values = []
    for where, triple in (("Server", local), ("Off-site", offsite)):
        values.append(
            (
                _count(triple[0], f"{where} daily", minimum=FLOOR.daily),
                _count(triple[1], f"{where} weekly", minimum=FLOOR.weekly),
                _count(triple[2], f"{where} monthly", minimum=FLOOR.monthly),
            )
        )
    return values


def _current(s: BackupSchedule) -> list[tuple[int, int, int]]:
    return [
        (s.local_daily, s.local_weekly, s.local_monthly),
        (s.offsite_daily, s.offsite_weekly, s.offsite_monthly),
    ]


def lowers_below_defaults(new, now) -> bool:
    """True when any count goes down and ends below its default (7/4/12)."""
    defaults = (DEFAULTS.daily, DEFAULTS.weekly, DEFAULTS.monthly)
    return any(
        n < c and n < d
        for new_triple, now_triple in zip(new, now, strict=True)
        for n, c, d in zip(new_triple, now_triple, defaults, strict=True)
    )


def _set_counts(s: BackupSchedule, values) -> None:
    (s.local_daily, s.local_weekly, s.local_monthly) = values[0]
    (s.offsite_daily, s.offsite_weekly, s.offsite_monthly) = values[1]


def _words(values) -> str:
    return f"server {Counts(*values[0]).text()}; off-site {Counts(*values[1]).text()}"


def save(*, mode, run_at, local: tuple, offsite: tuple, actor, request=None) -> BackupSchedule:
    """Save the schedule. Sysadmins (``system.run_task``). Never below the
    floors (7 daily, 4 weekly, 3 monthly). Counts that go below the defaults
    are not changed now: they are proposed for a board member to agree, then
    take effect after a 48-hour notice (``s.lowering`` names the proposal)."""
    policy.require(actor, "system.run_task")
    if mode not in BackupSchedule.Mode.values:
        raise ScheduleError("Choose every day or off.")
    if not isinstance(run_at, datetime.time):
        raise ScheduleError("Enter the time of day as hours and minutes.")
    values = _counts(local, offsite)
    lowering = None
    with transaction.atomic():
        s = BackupSchedule.objects.select_for_update().get(pk=BackupSchedule.get().pk)
        s.mode, s.run_at = mode, run_at.replace(second=0, microsecond=0)
        window = restart_window.locked()  # D-JOB-TIMES: no backup in the restart window
        if mode == BackupSchedule.Mode.DAILY and window.covers(s.run_at):
            raise ScheduleError(
                f"The restart window is {window.words}, and no backup starts in it. Choose a "
                "time outside it, or move the window first on Scheduled jobs and restarts."
            )
        now = _current(s)
        lower = lowers_below_defaults(values, now)
        if lower:
            from core import approval_rules, fresh_mfa

            if approval_rules.fresh_on(RULE) and (
                request is None
                or not fresh_mfa.is_fresh(request, seconds=approval_rules.fresh_seconds(RULE))
            ):
                raise ScheduleError(
                    fresh_mfa.refusal(
                        request,
                        "Keeping fewer backups than the defaults needs a fresh check: confirm "
                        "it's you with your passkey or authenticator app, then save again.",
                        seconds=approval_rules.fresh_seconds(RULE),
                    )
                )
            if pending_lowering() is not None:
                raise ScheduleError(
                    "A lower retention is already waiting for the board: it takes effect or is "
                    "canceled first."
                )
        else:
            _set_counts(s, values)
        s.updated_by, s.updated_at = actor, timezone.now()
        s.save()
        if lower:
            from core import approval_rules

            lowering = approval_rules.propose(
                RULE,
                LOWER_KIND,
                actor=actor,
                request=request,
                payload={"values": [list(v) for v in values]},
                summary=f"Keep fewer backups ({_words(values)})",
            )
    record_event(
        "system.backup_schedule_saved",
        actor=actor,
        request=request,
        metadata={
            "mode": mode,
            "run_at": f"{s.run_at:%H:%M}",
            "local": "/".join(map(str, values[0])),
            "offsite": "/".join(map(str, values[1])),
            "lowering_proposed": lowering is not None,
        },
    )
    s.refresh_from_db()
    s.lowering = lowering
    return s


def pending_lowering():
    from core import delayed

    for action in delayed.open_actions(LOWER_KIND):
        return action
    return None


def _apply_lowering(action) -> str:
    """The board agreed and the notice passed: the proposed counts apply
    (still never below the floors)."""
    try:
        values = _counts(*[tuple(v) for v in action.payload["values"]])
    except (KeyError, TypeError, ValueError, ScheduleError):
        return "The proposed counts could not be read; nothing was changed."
    with transaction.atomic():
        s = BackupSchedule.objects.select_for_update().get(pk=BackupSchedule.get().pk)
        _set_counts(s, values)
        s.updated_at = timezone.now()
        s.save()
    return ""


def _lowering_url(action) -> str:
    from django.urls import reverse

    return reverse("security_level") + "#notices"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        LOWER_KIND,
        delayed.Handler(
            apply=_apply_lowering,
            url=_lowering_url,
            area="Backups",
            agree_needs_fresh=True,
            rule_key=RULE,
        ),
    )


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
        if where == "offsite":
            listed = set(stamps)  # the clean-up reads the older copies too (#590)
            stamps += [s for s in inv["offsite_older"] if s not in listed]
        # An off-site copy made before 0.174 carries its mark on the server only.
        marked = points if where == "local" else [*points, *inv["local"]]
        kept_marked = frozenset(p.stamp for p in marked if p.kept)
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
        # The marker moves only with a task asked for (CodeRabbit sweep): a
        # refused request (another task started) is tried again next time.
        if _request(
            HostTask.Kind.PRUNE_BACKUPS,
            then=lambda: BackupSchedule.objects.filter(pk=1).update(pruned_after_task_id=newest.pk),
        ):
            return "prune"
        return ""
    if s.mode != BackupSchedule.Mode.DAILY or s.last_scheduled_on == local.date():
        return ""
    due = timezone.make_aware(
        datetime.datetime.combine(local.date(), s.run_at), timezone.get_current_timezone()
    )
    if now < due or now >= due + datetime.timedelta(hours=6):
        return ""

    def mark():
        BackupSchedule.objects.filter(pk=1).update(last_scheduled_on=local.date())

    # Only a backup that succeeded counts as "one just ran" (CodeRabbit
    # sweep): a failed or refused one never stands in for today's.
    done = (
        HostTask.objects.filter(kind=HostTask.Kind.BACKUP, state=HostTask.State.SUCCEEDED)
        .exclude(finished_at__isnull=True)
        .order_by("-finished_at")
        .first()
    )
    if done and now - done.finished_at < RECENT:
        mark()
        return ""  # one just ran (the server's own timer, or by hand)
    # Today is marked only together with the task asked for, so a refused
    # request (another task started meanwhile) is tried again in five minutes.
    return "backup" if _request(HostTask.Kind.BACKUP, then=mark) else ""


def _request(kind: str, then=None) -> bool:
    """A server task asked for by the portal itself (no person): at most one
    at a time, refused quietly when another is active. ``then`` runs in the
    same transaction, only when the task was made."""
    try:
        with transaction.atomic():
            HostTask.objects.create(kind=kind)
            if then is not None:
                then()
    except Exception:
        return False
    record_event("system.task_requested", actor=None, metadata={"kind": kind})
    return True


def request_again() -> bool:
    """The scheduled backup failed: ask for it once more (``core.failed_work``). False while
    another server task runs or the server's agent doesn't answer."""
    if HostTask.objects.filter(state__in=HostTask.ACTIVE).exists() or not host_tasks.agent_ok(
        timezone.now()
    ):
        return False
    return _request(HostTask.Kind.BACKUP)


# --- The time of day, in words -------------------------------------------------------------

# Friendlier names for the zones a US community is likely to use; any other
# zone is shown by its IANA name.
ZONE_WORDS = {
    "America/New_York": "Eastern",
    "America/Detroit": "Eastern",
    "America/Chicago": "Central",
    "America/Denver": "Mountain",
    "America/Phoenix": "Mountain (Arizona)",
    "America/Los_Angeles": "Pacific",
    "America/Anchorage": "Alaska",
    "Pacific/Honolulu": "Hawaii",
}


def _clock(t: datetime.time) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def clock_words(run_at: datetime.time, now=None) -> dict:
    """The schedule's time of day as people read it. The time is the
    community's clock time (the worker reads it in the community's zone,
    D125), so the page names that zone and gives the same moment on the
    server's own clock (UTC) for today's date (daylight saving included).
    Nothing stored changes."""
    from community import site_time

    zone_name = site_time.name()
    zone = site_time.zone()
    today = timezone.localtime(now or timezone.now(), zone).date()
    local = datetime.datetime.combine(today, run_at, tzinfo=zone)
    server = local.astimezone(datetime.UTC)
    words = ZONE_WORDS.get(zone_name, zone_name)
    community = f"{_clock(run_at)} {words} time" if zone_name != "UTC" else f"{_clock(run_at)} UTC"
    if zone_name == "UTC":
        line = f"{community}, the same as the server's clock."
    else:
        day = ""
        if server.date() > today:
            day = " the next day"
        elif server.date() < today:
            day = " the day before"
        line = f"{community} is {_clock(server.time())}{day} on the server's clock (UTC)."
    return {
        "community": community,
        "server": f"{_clock(server.time())} UTC",
        "zone": zone_name,
        "line": line,
    }
