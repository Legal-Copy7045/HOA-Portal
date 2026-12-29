"""Scheduled jobs at the community's own clock times (0.48.0, D125).

A daily, weekly or monthly job is registered with ``local("30 2 * * *")``
instead of ``app.periodic``: its cron is read in the community's time zone
(``community.site_time``), so "nightly at 02:30" means 02:30 where the
homes are, whatever the server's clock. Procrastinate evaluates a periodic
task's cron in the task's ``tzinfo``; ``apply_zone`` gives every local task
the community's zone and ``apply`` the times a sysadmin chose on Scheduled jobs
(``core.job_times``, D-JOB-TIMES): at worker start-up (``manage.py run_worker``) and
again every few minutes (``core.tasks.worker_heartbeat``), so a change reaches the
scheduler without a restart. Jobs every few minutes or
every hour stay on ``app.periodic`` (the zone does not change when they run).

Daylight saving time follows the zone: a time that does not exist on the
spring-forward night (02:30 in New York) runs at the next existing time, as
croniter does. An hour that happens twice in the autumn (1:00 to 1:59 AM) would run twice, so
no daily job has a time in it (``core.job_times``).
"""

from __future__ import annotations

import datetime
import time
import zoneinfo

import attr

# (task name, periodic id) of the jobs whose cron is community time -> that cron, as written.
LOCAL: dict[tuple[str, str], str] = {}


def _app():
    from procrastinate.contrib.django import app

    return app


def local(cron: str, *, periodic_id: str = "", **kwargs):
    """``@app.periodic`` for a cron in the community's time zone."""
    from community import site_time

    zone = zoneinfo.ZoneInfo(site_time.server_default())
    periodic = _app().periodic(cron=cron, periodic_id=periodic_id, tzinfo=zone, **kwargs)

    def decorator(task):
        result = periodic(task)
        LOCAL[(task.name, periodic_id)] = cron
        return result

    return decorator


def apply_zone(name: str | None = None) -> int:
    """Read every local job's cron in ``name`` (default: the community's
    zone). Returns how many jobs changed zone."""
    from community import site_time

    zone = zoneinfo.ZoneInfo(name or site_time.name())
    registry = _app().periodic_registry.periodic_tasks
    changed = 0
    for key in sorted(LOCAL):
        pt = registry.get(key)
        if pt is None or pt.tzinfo == zone:
            continue
        registry[key] = attr.evolve(pt, tzinfo=zone)
        changed += 1
    return changed


def apply() -> int:
    """The community's zone, and each job's time of day in force today. Returns how many
    jobs changed. A new time never brings back a run of the day before it counted: that
    one is marked as asked for first, as the scheduler itself does (one mark per time)."""
    from django.db import connection

    from core import job_times

    changed = apply_zone()
    registry = _app().periodic_registry.periodic_tasks
    for key, (cron, started) in job_times.crons().items():
        pt = registry.get(key)
        if pt is None:
            continue
        new = attr.evolve(pt, cron=cron)
        if started is not None:
            due = round(new.croniter.get_prev(ret_type=float, start_time=time.time()))
            midnight = datetime.datetime.combine(started, datetime.time(), tzinfo=pt.tzinfo)
            if due < midnight.timestamp():
                with connection.cursor() as cur:
                    cur.execute(
                        "INSERT INTO procrastinate_periodic_defers "
                        "(task_name, periodic_id, defer_timestamp) "
                        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        [*key, due],
                    )
        if pt.cron != cron:
            registry[key] = new
            changed += 1
    return changed


def schedule() -> list[dict]:
    """Every periodic job, its cron and the zone it is read in (for tests
    and the simulation)."""
    out = []
    for (name, pid), pt in sorted(_app().periodic_registry.periodic_tasks.items()):
        out.append(
            {
                "task": name,
                "periodic_id": pid,
                "cron": pt.cron,
                "zone": str(pt.tzinfo) if (name, pid) in LOCAL and pt.tzinfo else "UTC",
                "local": (name, pid) in LOCAL,
            }
        )
    return out
