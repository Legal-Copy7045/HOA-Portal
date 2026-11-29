"""Scheduled jobs at the community's own clock times (0.48.0, D125).

A daily, weekly or monthly job is registered with ``local("30 2 * * *")``
instead of ``app.periodic``: its cron is read in the community's time zone
(``community.site_time``), so "nightly at 02:30" means 02:30 where the
homes are, whatever the server's clock. Procrastinate evaluates a periodic
task's cron in the task's ``tzinfo``; ``apply_zone`` gives every local task
the community's zone at worker start-up (``core.apps``) and again every
few minutes (``core.tasks.worker_heartbeat``), so a zone saved on Community
settings reaches the scheduler without a restart. Jobs every few minutes or
every hour stay on ``app.periodic`` (the zone does not change when they run).

Daylight saving time follows the zone: a time that does not exist on the
spring-forward night (02:30 in New York) runs at the next existing time, as
croniter does, and an hour that happens twice in the autumn runs once.
"""

from __future__ import annotations

import zoneinfo

import attr

# (task name, periodic id) of the jobs whose cron is community time.
LOCAL: set[tuple[str, str]] = set()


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
        LOCAL.add((task.name, periodic_id))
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
