"""The scheduled jobs as a timeline: how long each takes, what overlaps, and Autoschedule
(D-JOB-PLAN, owner 2026-12-26: "show a timeline, daily and weekly/monthly ... the job and the
duration, plus if I'm changing something, what it conflicts with ... an "autoschedule" feature").

* **Lengths** come from the worker's own record of the last two weeks (``procrastinate_events``),
  the backup's from its last server tasks. A job without a run there gets ``GUESS``, marked as an
  estimate. One odd run is left out once there are five.
* **An overlap is advice**, never a refusal: the worker runs two jobs at a time and lets the
  rest wait. What is refused stays in ``job_times.problem``.
* **Autoschedule** (``propose``) keeps every job that already has room, money jobs first, and
  moves each other one to the free time nearest its own. Every step keeps the limits, the
  order, the restart window and the backup clear, so a job it finds no room for can stay where
  it is. Nothing is saved until a sysadmin applies what the page showed (``apply``).
"""

from __future__ import annotations

import calendar
import datetime
import math
from dataclasses import dataclass

from django.core import signing
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from core import job_health, job_times, policy, restart_window
from core.models import BackupSchedule, HostTask, JobTime

GUESS = 1  # minutes, for a job without a run in the last two weeks
GUESS_BACKUP = 15
SPACES = (3, 5, 10)  # minutes between jobs, for Autoschedule
SPACE = 5
SALT = "core.job_plan"
SHOWN_FOR = 3600  # seconds a proposal can be applied

GROUPS = dict(job_times.GROUPS)
FILLS = {"money": "c-in", "people": "c-flow-out", "decisions": "c-out", "upkeep": "c-upkeep"}


@dataclass(frozen=True)
class Slot:
    """One thing on the timeline."""

    name: str
    title: str
    start: int  # minute of the day
    length: int  # minutes, at least 1
    estimate: bool
    days: frozenset[int]  # weekdays it can fall on, Monday 0
    fill: str

    @property
    def end(self) -> int:
        return self.start + self.length

    @property
    def at(self) -> str:
        return clock(self.start)

    @property
    def until(self) -> str:
        return clock(self.end % 1440)

    @property
    def takes(self) -> str:
        return f"about {self.length} min"


def clock(minute: int) -> str:
    return job_times.clock(_time(minute))


def _time(minute: int) -> datetime.time:
    return datetime.time(minute // 60, minute % 60)


def _minute(at: datetime.time) -> int:
    return at.hour * 60 + at.minute


# --- How long each takes --------------------------------------------------------------------


def _length(seconds: list[float]) -> int:
    """Minutes to plan for: the longest run, without the one odd one once there are five."""
    runs = sorted(seconds)
    return max(1, math.ceil((runs[-2] if len(runs) >= 5 else runs[-1]) / 60))


def lengths() -> dict[str, int]:
    """Minutes of each job that finished in the last two weeks (the worker keeps little more)."""
    since = timezone.now() - datetime.timedelta(days=14)
    with connection.cursor() as cur:
        cur.execute(
            "SELECT task_name, array_agg(seconds) FROM ("
            "SELECT j.task_name, extract(epoch FROM max(e.at) FILTER (WHERE e.type = 'succeeded') "
            "- max(e.at) FILTER (WHERE e.type = 'started'))::float8 AS seconds "
            "FROM procrastinate_jobs j JOIN procrastinate_events e ON e.job_id = j.id "
            "WHERE j.status = 'succeeded' AND j.task_name = ANY(%s) "
            "GROUP BY j.id, j.task_name "
            "HAVING max(e.at) FILTER (WHERE e.type = 'succeeded') >= %s) runs "
            "WHERE seconds >= 0 GROUP BY task_name",
            [[task for task, _pid, _cron in job_times._usual().values()], since],
        )
        return {job_health.short_name(task): _length(runs) for task, runs in cur.fetchall()}


def _backup_length() -> int | None:
    done = HostTask.objects.filter(
        kind=HostTask.Kind.BACKUP,
        state=HostTask.State.SUCCEEDED,
        started_at__isnull=False,
        finished_at__isnull=False,
    ).order_by("-finished_at")[:7]
    runs = [(task.finished_at - task.started_at).total_seconds() for task in done]
    return _length(runs) if runs else None


# --- The timeline ---------------------------------------------------------------------------


def _weekdays(cron: str) -> frozenset[int]:
    day, _month, weekday = cron.split()[2:]
    if day != "*" or weekday == "*":  # the 1st can be any day of the week
        return frozenset(range(7))
    return frozenset((d - 1) % 7 for d in job_times._field(weekday, 8))


def slots(times: dict[str, datetime.time] | None = None) -> dict[str, Slot]:
    """Every movable job at ``times`` (default: once every saved change counts)."""
    times = job_times.coming() if times is None else times
    took = lengths()
    return {
        name: Slot(
            name=name,
            title=job_health.what(name),
            start=_minute(times[name]),
            length=took.get(name, GUESS),
            estimate=name not in took,
            days=_weekdays(cron),
            fill=FILLS[job_times.JOBS[name].group],
        )
        for name, (_task, _pid, cron) in job_times._usual().items()
    }


def backup() -> Slot | None:
    saved = BackupSchedule.objects.filter(pk=1).first() or BackupSchedule()
    if saved.mode != BackupSchedule.Mode.DAILY:
        return None
    took = _backup_length()
    return Slot(
        name="backup",
        title="The backup",
        start=_minute(saved.run_at),
        length=took or GUESS_BACKUP,
        estimate=took is None,
        days=frozenset(range(7)),
        fill="c-ink",
    )


def _meet(a: Slot, b: Slot, space: int = 0) -> bool:
    """Also over midnight: ``later`` is how many days after ``a``'s day ``b`` starts."""
    if a.name == b.name:
        return False
    for later in (-1, 0, 1):
        start = b.start + 1440 * later
        near = a.start < start + b.length + space and start < a.end + space
        if near and any((day + later) % 7 in b.days for day in a.days):
            return True
    return False


def overlaps(slot: Slot, others) -> list[Slot]:
    """What runs at the same time as ``slot`` on a day they share, in order."""
    return sorted((o for o in others if _meet(slot, o)), key=lambda o: (o.start, o.title))


def _into_window(slot: Slot, window: restart_window.Window) -> bool:
    """Whether any minute of it falls in the restart window."""
    return any(window.covers(_time(m % 1440)) for m in range(slot.start, slot.end))


# --- Autoschedule ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Move:
    slot: Slot
    to: int

    @property
    def new(self) -> str:
        return clock(self.to)

    @property
    def by(self) -> str:
        minutes = self.to - self.slot.start
        size, way = abs(minutes), "later" if minutes > 0 else "earlier"
        return f"{size} min {way}" if size < 60 else f"{size // 60} h {size % 60} min {way}"


@dataclass(frozen=True)
class Proposal:
    moves: list[Move]
    stay: int
    stuck: list[Slot]  # overlapping still: no free time inside their limits
    token: str  # what "Apply" saves: these times, from the ones they replace


def _moved(slot: Slot, start: int) -> Slot:
    return Slot(**{**slot.__dict__, "start": start})


def _nearest(slot: Slot, fits) -> int | None:
    """The minute nearest the slot's own that ``fits``, the later one when two are as near."""
    job = job_times.JOBS[slot.name]
    first, last = _minute(job.earliest), _minute(job.latest)
    for away in range(1440):
        for minute in dict.fromkeys((slot.start + away, slot.start - away)):
            if first <= minute <= last and fits(_moved(slot, minute)):
                return minute
    return None


def nearest_free(slot: Slot, others: list[Slot], space: int = SPACE) -> int | None:
    """The free time nearest ``slot`` that the page would accept."""
    times, window = job_times.coming(), restart_window.current()

    def fits(at: Slot) -> bool:
        return (
            not job_times.problem(at.name, _time(at.start), times, window)
            and not _into_window(at, window)
            and not any(_meet(at, other, space) for other in others)
        )

    return _nearest(slot, fits)


def _choice(name: str, times: dict[str, datetime.time]) -> int:
    """How many minutes of the day a job may start at, between the jobs it depends on and the
    ones that depend on it."""
    job = job_times.JOBS[name]
    first = [job.earliest, *(times[other] for other in job.after)]
    last = [job.latest, *(times[n] for n, other in job_times.JOBS.items() if name in other.after)]
    return _minute(min(last)) - _minute(max(first))


def _spread(
    now: dict[str, Slot], space: int, fixed: Slot | None
) -> tuple[dict[str, int], list[Slot]]:
    """The new start of each job that moves, and the jobs left without room."""
    window = restart_window.current()
    times = {name: _time(slot.start) for name, slot in now.items()}
    placed: list[Slot] = [fixed] if fixed else []

    def fits(slot: Slot) -> bool:
        return (
            not job_times.problem(slot.name, _time(slot.start), times, window)
            and not _into_window(slot, window)
            and not any(_meet(slot, other, space) for other in placed)
        )

    by_time = sorted(now.values(), key=lambda s: (s.start, s.name))
    waiting = []
    for slot in sorted(by_time, key=lambda s: job_times.JOBS[s.name].group != "money"):
        (placed if fits(slot) else waiting).append(slot)
    new, before = {}, dict(times)

    def place(slots: list[Slot]) -> list[Slot]:
        """Moves each one it can and returns the rest, which stay where they are."""
        stuck = []
        for slot in slots:
            at = _nearest(slot, fits)
            if at is None:
                stuck.append(slot)
            elif at != slot.start:
                new[slot.name], times[slot.name] = at, _time(at)
            placed[:] = [s for s in placed if s.name != slot.name]
            placed.append(slot if at is None else _moved(slot, at))
        return stuck

    # The jobs with the least choice of times first, or the others take it. One that waited for
    # a job that has moved since gets another try.
    waiting.sort(key=lambda s: (_choice(s.name, before), s.start, s.name))
    return new, place(place(waiting))


def propose(space: int = SPACE) -> Proposal:
    now, fixed = slots(), backup()
    new, stuck = _spread(now, space, fixed)
    return _proposal(now, new, stuck, fixed)


def propose_usual() -> Proposal:
    """Every changed job back to the time it is written with."""
    now = slots()
    new = {name: _minute(job_times.usual_time(name)) for name in now}
    return _proposal(now, {n: at for n, at in new.items() if at != now[n].start}, [], backup())


def _proposal(
    now: dict[str, Slot], new: dict[str, int], stuck: list[Slot], fixed: Slot | None
) -> Proposal:
    moves = [Move(now[name], at) for name, at in new.items()]
    return Proposal(
        moves=sorted(moves, key=lambda m: (m.slot.start, m.slot.title)),
        stay=len(now) - len(moves),
        stuck=stuck,
        token=signing.dumps(
            {
                "new": new,
                "now": {name: slot.start for name, slot in now.items()},
                "around": _around(fixed),
            },
            salt=SALT,
        ),
    )


def _around(fixed: Slot | None) -> list:
    """What a proposal was made around: the backup, the window and the last change of a time.
    Times moved and moved back look the same, so the change itself counts."""
    window = restart_window.current()
    last = JobTime.objects.aggregate(at=Max("updated_at"))["at"]
    return [
        fixed.start if fixed else None,
        _minute(window.start),
        _minute(window.end),
        last.isoformat() if last else None,
    ]


def apply(actor, token: str, *, request=None) -> int:
    """Save exactly what the page showed; returns how many jobs moved."""
    try:
        shown = signing.loads(token, salt=SALT, max_age=SHOWN_FOR)
    except signing.BadSignature:  # an expired one too
        raise job_times.TimeRefused(
            "This proposal is more than an hour old, so nothing was saved. "
            "Look at the new one below."
        ) from None
    new, now = ({name: _time(at) for name, at in shown[key].items()} for key in ("new", "now"))
    policy.require(actor, job_times.PERMISSION)
    with transaction.atomic():
        restart_window.locked()  # the backup's time is changed under it too
        if _around(backup()) != shown["around"]:
            raise job_times.TimeRefused(job_times.CHANGED)
        return job_times.save_all(actor, new, now, request=request)


# --- What the pages show --------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    slot: Slot
    row: job_times.Row | None  # None: the backup
    meets: list[Slot]

    @property
    def x(self) -> int:  # on a track of one hour
        return self.slot.start % 60


def day(now=None) -> dict:
    """The day view: each hour with its jobs, and what overlaps."""
    rows, jobs, fixed = job_times.rows(now), slots(), backup()
    everything = [*jobs.values(), *([fixed] if fixed else [])]
    everything.sort(key=lambda s: (s.start, s.title))
    lines = [Line(s, rows.get(s.name), overlaps(s, everything)) for s in everything]
    window = restart_window.current()
    hours = []
    for hour in range(24):
        found = [line for line in lines if line.slot.start // 60 == hour]
        opens = window.words if window.start.hour == hour else ""
        if found or opens:
            hours.append((clock(hour * 60).replace(":00", ""), found, opens))
    return {
        "hours": hours,
        "lanes": [
            (6 + 18 * n, [line.slot for line in lines if line.slot.fill == FILLS[group]])
            for n, group in enumerate(GROUPS)
        ],
        "backup": fixed,
        "window_bars": _window_bars(),
        "overlapping": sum(1 for line in lines if line.meets),
        "estimates": any(line.slot.estimate for line in lines),
        "legend": [(FILLS[key], title) for key, title in job_times.GROUPS],
    }


def _window_bars() -> list[tuple[int, int]]:
    """(from, minutes) of the restart window on a day; two over midnight."""
    window = restart_window.current()
    start = _minute(window.start)
    end = start + window.minutes
    return [(start, end - start)] if end <= 1440 else [(0, end - 1440), (start, 1440 - start)]


def _runs_on(cron: str, day: datetime.date) -> bool:
    first = cron.split()[2]
    return day.day == int(first) if first != "*" else day.weekday() in _weekdays(cron)


def _dates(days: list[datetime.date], *, brief: bool = False) -> list[dict]:
    """For each date: what runs that is not there every day. ``brief``: the weekly ones and
    those of Monday to Friday are counted, not named."""
    from core import dr_test

    crons = {name: cron for name, (_task, _pid, cron) in job_times._usual().items()}
    rare = {name for name, cron in crons.items() if cron.split()[2:] != ["*", "*", "*"]}
    saved = list(JobTime.objects.all())
    base, window = slots(), restart_window.row()
    middle = restart_window.current()
    # A window over midnight: its second half belongs to the next day.
    software = (window.software_day + (middle.middle < middle.start)) % 7
    tests = dr_test.enabled()
    out = []
    for date in days:
        times = job_times.in_force(saved, date)
        found = [
            _moved(base[name], _minute(times[name])) for name in rare if _runs_on(crons[name], date)
        ]
        weekly = sum(len(s.days) == 1 for s in found) if brief else 0
        weekday = sum(1 < len(s.days) < 7 for s in found) if brief else 0
        items = [
            (s.start, s.title, s.takes + (" (estimate)" if s.estimate else ""), s.fill)
            for s in found
            if not brief or len(s.days) == 7
        ]
        if date.weekday() == software:
            title = "Updates of the server's own software"
            items.append((_minute(middle.middle), title, "", "c-ink"))
        noon = timezone.make_aware(datetime.datetime.combine(date, datetime.time(12)))
        slot = dr_test.quarter_slot(noon)
        if tests and slot.date() == date:
            items.append((_minute(slot.time()), "The quarterly recovery test", "", "c-ink"))
        out.append(
            {
                "date": date,
                "items": [(clock(i[0]), *i[1:]) for i in sorted(items)],
                "weekly": weekly,
                "weekday": weekday,
                "today": date == timezone.localdate(),
            }
        )
    return out


def daily_count() -> int:
    """Jobs that run every day, the backup with them."""
    crons = [cron for _task, _pid, cron in job_times._usual().values()]
    return sum(cron.split()[2:] == ["*", "*", "*"] for cron in crons) + bool(backup())


def week() -> list[dict]:
    today = timezone.localdate()
    return _dates([today + datetime.timedelta(days=n) for n in range(7)])


def month(first: datetime.date) -> dict:
    """One month, Sunday first; ``blank``: the empty places before the 1st."""
    last = calendar.monthrange(first.year, first.month)[1]
    return {
        "first": first,
        "blank": range((first.weekday() + 1) % 7),
        "dates": _dates([first.replace(day=n) for n in range(1, last + 1)], brief=True),
        "before": (first - datetime.timedelta(days=1)).replace(day=1),
        "after": first + datetime.timedelta(days=last),
    }


def check(name: str, run_at: datetime.time) -> dict:
    """What a time would meet, before it is saved: refused, overlapping, or free."""
    jobs, fixed = slots(), backup()
    others = [s for s in jobs.values() if s.name != name] + ([fixed] if fixed else [])
    slot = _moved(jobs[name], _minute(run_at))
    window = restart_window.current()
    refused = job_times.problem(name, _time(slot.start), job_times.coming(), window)
    meets = overlaps(slot, others)
    late = not refused and _into_window(slot, window)
    free = nearest_free(slot, others) if refused or meets or late else None

    def away(s: Slot) -> int:  # minutes after this job, before it when negative, also over midnight
        return (s.start - slot.start + 720) % 1440 - 720

    near = [s for s in others if s in meets or (s.days & slot.days and abs(away(s)) <= 60)]
    lines = sorted([*near, slot], key=lambda s: (away(s), s.title))
    return {
        "slot": slot,
        "refused": refused,
        "meets": meets,
        "late": late,
        "free": None if free is None else (clock(free), f"{_time(free):%H:%M}"),
        "around": [
            {"slot": s, "x": away(s) + 60, "own": s is slot, "meets": s in meets} for s in lines
        ],
    }
