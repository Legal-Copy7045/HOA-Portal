"""The trend graphs on System administration (D-SYSADMIN, owner 2026-12-18:
"maybe some graphs to show what's going on would be good too").

Six small charts, drawn as inline SVG on the server (no chart library, no
script, nothing for the content security policy to allow): disk and
database, memory, email sent per day, server errors and failed jobs per day,
nightly backups, and this month's AI spend. Every figure is a count, a size
or a time: no names, addresses or text. Each chart also carries one sentence
that says the same thing in words, read out instead of the drawing.

Each part fails on its own: a chart whose data cannot be read is left out,
and the page still loads.
"""

from __future__ import annotations

import datetime
import logging

from django.db.models import Count
from django.utils import timezone

logger = logging.getLogger(__name__)

DAYS = 30
MEMORY_DAYS = 7
# The drawing's own units (the SVG stretches to the card's width).
WIDTH, HEIGHT, PAD = 300, 70, 6


def _zone():
    from community import site_time

    return site_time.zone()


def _day_starts(days: int, now=None) -> list[datetime.datetime]:
    """The start of each of the last ``days`` local days, oldest first, plus
    the start of tomorrow (so there are days + 1 boundaries)."""
    zone = _zone()
    today = (now or timezone.now()).astimezone(zone).date()
    first = today - datetime.timedelta(days=days - 1)
    return [
        datetime.datetime.combine(first + datetime.timedelta(days=i), datetime.time.min, zone)
        for i in range(days + 1)
    ]


def _bucket(times_values, starts) -> list[int]:
    """Sum (time, value) pairs into the days ``starts`` bounds."""
    out = [0] * (len(starts) - 1)
    for at, value in times_values:
        if at is None or at < starts[0] or at >= starts[-1]:
            continue
        for i in range(len(out)):
            if at < starts[i + 1]:
                out[i] += int(value or 0)
                break
    return out


def line(values, *, low=None, high=None) -> dict:
    """Points for a polyline and the area under it, scaled into the
    drawing. ``low``/``high`` fix the scale (else the data's own range)."""
    values = [float(v) for v in values]
    if len(values) < 2:
        return {}
    lo = min(values) if low is None else low
    hi = max(values) if high is None else high
    span = (hi - lo) or 1.0
    step = (WIDTH - 2 * PAD) / (len(values) - 1)
    pts = []
    for i, v in enumerate(values):
        x = PAD + i * step
        y = HEIGHT - PAD - (min(max(v, lo), hi) - lo) * (HEIGHT - 2 * PAD) / span
        pts.append((round(x, 1), round(y, 1)))
    base = HEIGHT - PAD
    points = " ".join(f"{x},{y}" for x, y in pts)
    area = f"{pts[0][0]},{base} {points} {pts[-1][0]},{base}"
    return {"points": points, "area": area, "last": pts[-1]}


def level(value, *, low, high) -> float:
    """The y of a fixed value (a limit line) on the same scale."""
    span = (high - low) or 1.0
    v = min(max(float(value), low), high)
    return round(HEIGHT - PAD - (v - low) * (HEIGHT - 2 * PAD) / span, 1)


def bars(values, *, high=None, flagged=()) -> list[dict]:
    """One rectangle per value, scaled to ``high`` (else the largest)."""
    values = [max(0, int(v or 0)) for v in values]
    if not values:
        return []
    top = high or max(values) or 1
    width = (WIDTH - 2 * PAD) / len(values)
    out = []
    for i, v in enumerate(values):
        h = 0.0 if not v else max(1.5, min(v, top) * (HEIGHT - 2 * PAD) / top)
        out.append(
            {
                "x": round(PAD + i * width + 1, 1),
                "y": round(HEIGHT - PAD - h, 1),
                "w": round(max(width - 2, 1), 1),
                "h": round(h, 1),
                "flag": i in flagged,
            }
        )
    return out


def _span_words(starts) -> tuple[str, str]:
    return (f"{starts[0]:%b} {starts[0].day}", f"{starts[-2]:%b} {starts[-2].day}")


# --- The six charts ---------------------------------------------------------------------


def disk_and_database(now=None) -> dict | None:
    from core import growth

    rows = growth.recent(DAYS, now=now)
    disk = [
        (r.disk_total_bytes - r.disk_free_bytes) * 100 / r.disk_total_bytes
        for r in rows
        if r.disk_total_bytes and r.disk_free_bytes is not None
    ]
    if len(rows) < 2:
        return None
    latest = rows[-1]
    est = growth.estimate(rows)
    used = round(disk[-1]) if disk else None
    values = disk if len(disk) >= 2 else [r.database_bytes for r in rows]
    if len(disk) >= 2:
        lo, hi = max(0.0, min(disk) - 2), min(100.0, max(disk) + 2)
        drawn = line(values, low=lo, high=hi)
    else:
        drawn = line(values)
    days = est.get("days_left")
    note = (
        f"Disk full in about {days} days at this rate."
        if days is not None
        else "Not enough days yet for an estimate."
    )
    return {
        "key": "disk",
        "title": "Disk and database",
        "figure": (f"{used}% used · " if used is not None else "")
        + f"{round(latest.database_bytes / 1_000_000)} MB database",
        "line": drawn,
        "from": f"{rows[0].taken_on:%b} {rows[0].taken_on.day}",
        "to": f"{latest.taken_on:%b} {latest.taken_on.day}",
        "note": note,
        "words": (
            f"Disk in use over the last {len(rows)} days"
            + (f", now {used}%" if used is not None else "")
            + f"; database {round(latest.database_bytes / 1_000_000)} MB. {note}"
        ),
        "area": "files",
    }


def memory(now=None) -> dict | None:
    from core.models import ServerSample

    since = (now or timezone.now()) - datetime.timedelta(days=MEMORY_DAYS)
    rows = list(ServerSample.objects.filter(hour__gte=since).order_by("hour"))
    if len(rows) < 2:
        return {
            "key": "memory",
            "title": "Memory in use",
            "figure": "",
            "empty": "Recorded every hour from this release: the line starts after two hours.",
            "words": "No memory history yet.",
            "area": "files",
        }
    total = max(r.mem_total_mb for r in rows) or 1
    used = [r.mem_used_mb for r in rows]
    last = rows[-1]
    # "now" only while the agent reports (#333 SIR-506).
    at = last.hour.astimezone(_zone())
    fresh = (now or timezone.now()) - last.hour < datetime.timedelta(hours=3)
    newest = "now" if fresh else f"{at:%b} {at.day}, {at:%-I %p}"
    return {
        "key": "memory",
        "title": "Memory in use",
        "figure": f"{last.mem_used_mb / 1024:.1f} of {last.mem_total_mb / 1024:.1f} GB",
        "line": line(used, low=0, high=total),
        "limit_y": level(total * 0.9, low=0, high=total),
        "limit_label": "90%",
        "from": f"{rows[0].hour.astimezone(_zone()):%b} {rows[0].hour.astimezone(_zone()).day}",
        "to": newest,
        "note": f"Last {MEMORY_DAYS} days, every hour · swap {last.swap_used_mb} MB",
        "words": (
            f"Memory in use over the last {MEMORY_DAYS} days: {newest} "
            f"{last.mem_used_mb / 1024:.1f} of {last.mem_total_mb / 1024:.1f} GB, highest "
            f"{max(used) / 1024:.1f} GB."
        ),
        "area": "files",
    }


def email_per_day(now=None) -> dict | None:
    from comms import usage
    from comms.models import OutgoingEmail
    from core.scoping import system_access

    starts = _day_starts(DAYS, now)
    with system_access("email usage counts"):
        rows = (
            OutgoingEmail.objects.filter(sent_at__gte=starts[0], sent_at__lt=starts[-1])
            .exclude(provider="held")
            .values_list("sent_at", "recipients")
        )
        per_day = _bucket(rows, starts)
    limit = usage.limits().get("daily")
    top = max([*per_day, limit or 0, 1])
    top = int(top * 1.1) + 1
    busiest = max(range(len(per_day)), key=lambda i: per_day[i])
    first, last = _span_words(starts)
    return {
        "key": "email",
        "title": "Email sent per day",
        "figure": f"limit {limit:,} a day" if limit else "no daily limit",
        "bars": bars(per_day, high=top),
        "limit_y": level(limit, low=0, high=top) if limit else None,
        "limit_label": f"{limit:,}" if limit else "",
        "from": first,
        "to": last,
        "note": (
            f"Busiest day {starts[busiest]:%b} {starts[busiest].day}: {per_day[busiest]:,}"
            if per_day[busiest]
            else "No email sent in these days."
        ),
        "words": (
            f"Email sent each day for the last {DAYS} days: {sum(per_day):,} in all, "
            f"{per_day[-1]:,} today" + (f", against a limit of {limit:,} a day." if limit else ".")
        ),
        "area": "usage",
    }


def errors_and_jobs(now=None) -> dict | None:
    from django.db import connection

    from core.job_health import CUT_OFF_EVENT
    from core.models import ErrorTally

    starts = _day_starts(DAYS, now)
    errors = _bucket(
        ErrorTally.objects.filter(hour__gte=starts[0]).values_list("hour", "count"), starts
    )
    # Failed jobs from the job queue's own events (kept 14 days, core.tasks
    # remove_old_jobs): when each failed, never which task or what it was given.
    with connection.cursor() as cur:
        cur.execute(
            "SELECT e.at FROM procrastinate_events e WHERE e.type = 'failed' AND e.at >= %s "
            "AND NOT EXISTS (SELECT 1 FROM procrastinate_events c "
            "WHERE c.job_id = e.job_id AND c.type = %s)",
            [starts[0], CUT_OFF_EVENT],
        )
        jobs = _bucket([(at, 1) for (at,) in cur.fetchall()], starts)
    combined = [e + j for e, j in zip(errors, jobs, strict=True)]
    first, last = _span_words(starts)
    return {
        "key": "errors",
        "title": "Server errors and failed jobs",
        "figure": f"{sum(errors):,} errors · {sum(jobs):,} jobs",
        "bars": bars(combined, flagged={i for i, j in enumerate(jobs) if j}),
        "from": first,
        "to": last,
        "legend": True,
        "note": "Failed jobs are kept 14 days.",
        "words": (
            f"Over the last {DAYS} days: {sum(errors):,} server errors and "
            f"{sum(jobs):,} failed background jobs; {sum(1 for c in combined if c)} days had any."
        ),
        "area": "errors",
    }


def nightly_backups(now=None) -> dict | None:
    from core.models import HostTask

    starts = _day_starts(DAYS, now)
    rows = HostTask.objects.filter(
        kind=HostTask.Kind.BACKUP, requested_at__gte=starts[0], requested_at__lt=starts[-1]
    ).values_list("requested_at", "state")
    days = ["none"] * DAYS
    for at, state in rows:
        for i in range(DAYS):
            if starts[i] <= at < starts[i + 1]:
                if state == HostTask.State.SUCCEEDED:
                    days[i] = "ok"
                elif state == HostTask.State.FAILED and days[i] != "ok":
                    days[i] = "failed"
                break
    done = days.count("ok")
    failed = [i for i, d in enumerate(days) if d == "failed"]
    first, last = _span_words(starts)
    note = (
        f"Last failed {starts[failed[-1]]:%b} {starts[failed[-1]].day}."
        if failed
        else "No failed backup in these days."
    )
    return {
        "key": "backups",
        "title": "Nightly backups",
        "figure": f"{done} of {DAYS} days done",
        "nights": [
            {"state": d, "day": f"{starts[i]:%b} {starts[i].day}"} for i, d in enumerate(days)
        ],
        "from": first,
        "to": last,
        "note": note,
        "words": (
            f"A backup finished on {done} of the last {DAYS} days, "
            f"{len(failed)} failed, {days.count('none')} had none. {note}"
        ),
        "area": "backups",
    }


def ai_spend(now=None) -> dict | None:
    from core import ai_usage
    from core.models import AIUsage

    first_day, start, _end = ai_usage.month_start(now)
    zone = _zone()
    today = (now or timezone.now()).astimezone(zone).date()
    days = (today - first_day).days + 1
    starts = [
        datetime.datetime.combine(first_day + datetime.timedelta(days=i), datetime.time.min, zone)
        for i in range(days + 1)
    ]
    per_day = _bucket(
        AIUsage.objects.filter(at__gte=start).values_list("at", "cost_micros"), starts
    )
    running, total = [], 0
    for v in per_day:
        total += v
        running.append(total)
    limit_micros = ai_usage.limit_cents() * 10_000
    calls = AIUsage.objects.filter(at__gte=start).aggregate(n=Count("id"))["n"] or 0
    high = max(limit_micros, total, 1)
    spent = ai_usage.dollars(total)
    limit = ai_usage.dollars(limit_micros) if limit_micros else ""
    return {
        "key": "ai",
        "title": "AI spend this month",
        "figure": f"{spent} of {limit}" if limit else spent,
        "line": line([0, *running] if len(running) < 2 else running, low=0, high=high),
        "limit_y": level(limit_micros * 0.8, low=0, high=high) if limit_micros else None,
        "limit_label": "80% warning" if limit_micros else "",
        "from": f"{first_day:%b} {first_day.day}",
        "to": f"{today:%b} {today.day}",
        "note": f"{calls:,} request{'s' if calls != 1 else ''} this month (estimated cost)",
        "words": (
            f"Estimated AI spend this month: {spent}"
            + (f" of a {limit} limit" if limit else "")
            + f", {calls:,} requests."
        ),
        "area": "usage",
    }


CHARTS = (disk_and_database, memory, email_per_day, errors_and_jobs, nightly_backups, ai_spend)


def charts(now=None) -> list[dict]:
    out = []
    for build in CHARTS:
        try:
            chart = build(now)
        except Exception:  # one chart never breaks the page
            logger.warning("trend chart %s could not be drawn", build.__name__, exc_info=True)
            chart = None
        if chart:
            out.append(chart)
    return out


# --- The hourly memory sample ----------------------------------------------------------


def record_sample(now=None) -> bool:
    """Store this hour's memory reading from the agent's last report (D39),
    once per hour; drop samples older than 30 days. False when there is no
    recent report (not on the VM, or the agent is silent)."""
    from core.health import resources
    from core.models import ServerSample, UpdateStatus

    now = now or timezone.now()
    status = UpdateStatus.objects.filter(pk=1).first()
    data = (status.host_resources if status else None) or {}
    if resources() is None or not data.get("mem_total_kb"):
        return False
    total_kb = int(data["mem_total_kb"])
    avail_kb = int(data.get("mem_available_kb") or 0)
    swap_kb = max(0, int(data.get("swap_total_kb") or 0) - int(data.get("swap_free_kb") or 0))
    hour = now.replace(minute=0, second=0, microsecond=0)
    ServerSample.objects.update_or_create(
        hour=hour,
        defaults={
            "mem_total_mb": total_kb // 1024,
            "mem_used_mb": max(0, total_kb - avail_kb) // 1024,
            "swap_used_mb": swap_kb // 1024,
            "load1": float(data.get("load1") or 0),
        },
    )
    ServerSample.objects.filter(hour__lt=now - datetime.timedelta(days=DAYS)).delete()
    return True
