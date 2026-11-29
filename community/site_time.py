"""The community's time zone (D125).

One IANA zone for the whole association (``CommunityProfile.time_zone``; blank
follows the server's ``TIME_ZONE`` setting). It is *activated* with
``django.utils.timezone.activate`` wherever code runs: for every web request
(``core.middleware.CommunityTimeZoneMiddleware``), every background job and
every management command (both wrapped by ``install_hooks``), so
``timezone.localdate()``, ``localtime()`` and the ``date`` template filters
all mean the community's day, never the server's clock or UTC.

The zone is read once and remembered for ``TTL`` seconds per process (and
dropped at once when it is saved in that process), so a change reaches the
worker within a minute without a query on every call.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import time
import zoneinfo

from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone

TTL = 30.0
_cache: dict = {"name": None, "until": 0.0}


@functools.cache
def all_names() -> tuple[str, ...]:
    """Every IANA zone name this server knows, sorted (the searchable list)."""
    return tuple(sorted(n for n in zoneinfo.available_timezones() if "/" in n or n == "UTC"))


def is_valid(name: str) -> bool:
    return bool(name) and name in all_names()


def server_default() -> str:
    return settings.TIME_ZONE


def reset() -> None:
    """Forget the remembered zone (after a save, and between tests)."""
    _cache["name"] = None
    _cache["until"] = 0.0


def _load() -> str:
    from community.models import CommunityProfile

    try:
        with transaction.atomic():  # a failed read must not poison an open transaction
            value = (
                CommunityProfile.objects.filter(pk=1).values_list("time_zone", flat=True).first()
            )
    except (DatabaseError, RuntimeError):  # no database yet or at all (fresh install, a test)
        return server_default()
    return value if value and is_valid(value) else server_default()


def name() -> str:
    """The community's zone name (IANA)."""
    now = time.monotonic()
    if _cache["name"] is None or now >= _cache["until"]:
        _cache["name"] = _load()
        _cache["until"] = now + TTL
    return _cache["name"]


def zone() -> zoneinfo.ZoneInfo:
    return zoneinfo.ZoneInfo(name())


def _offset_hours(zone_name: str) -> float:
    import datetime

    offset = datetime.datetime.now(zoneinfo.ZoneInfo(zone_name)).utcoffset()
    return offset.total_seconds() / 3600 if offset else 0.0


def change_notice(old: str, new: str) -> str:
    """The warning shown after the zone changed (empty when it did not):
    what moves, and that scheduled jobs keep the server's clock times."""
    if old == new:
        return ""
    shift = _offset_hours(new) - _offset_hours(old)
    if shift:
        direction = "later" if shift > 0 else "earlier"
        hours = f"{abs(shift):g} hour{'s' if abs(shift) != 1 else ''}"
        when = f"Local clock times are now {hours} {direction} than before."
    else:
        when = "Local clock times are the same as before right now."
    return (
        f"The time zone changed from {old} to {new}. {when} Scheduled jobs (monthly charges, "
        "late fees, reminders, nightly checks) run at fixed times on the server's clock, so "
        "they now fall at a different local hour. What counts as 'today' follows the new "
        "zone: check dates on anything due around midnight."
    )


@contextlib.contextmanager
def active():
    """Run a block in the community's zone, then restore what was active."""
    previous = getattr(timezone._active, "value", None)
    timezone.activate(zone())
    try:
        yield
    finally:
        if previous is None:
            timezone.deactivate()
        else:
            timezone.activate(previous)


def run_in_zone(func):
    """Wrap a job's function so it runs in the community's zone."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with active():
            return func(*args, **kwargs)

    wrapper._community_zone = True
    return wrapper


def _wrapped(func):
    """``func`` run in the community's zone, once only (coroutines are left
    as they are: no job that is a coroutine computes a date)."""
    if inspect.iscoroutinefunction(func) or getattr(func, "_community_zone", False):
        return func
    return run_in_zone(func)


# Commands that never need the community's zone (and may run with no database).
NO_DATABASE_COMMANDS = frozenset(
    {"collectstatic", "check", "makemigrations", "migrate", "help", "version", "compilemessages"}
)


def install_hooks() -> None:
    """Called once from ``core.apps``: every job and every management
    command runs in the community's zone."""
    from django.core.management.base import BaseCommand
    from procrastinate import tasks

    if getattr(tasks.Task, "_community_zone", False):
        return
    original_init = tasks.Task.__init__

    def init(self, func, *args, **kwargs):
        original_init(self, _wrapped(func), *args, **kwargs)

    # Tasks made from now on (the regression simulation defines some late)...
    tasks.Task.__init__ = init
    tasks.Task._community_zone = True
    # ...and the ones the apps' tasks modules already made when procrastinate
    # loaded them (it loads before this runs).
    from procrastinate.contrib.django import app

    for task in set(app.tasks.values()):
        task.func = _wrapped(task.func)

    original_execute = BaseCommand.execute

    def execute(self, *args, **options):
        command = type(self).__module__.rsplit(".", 1)[-1]
        if command in NO_DATABASE_COMMANDS:
            return original_execute(self, *args, **options)
        with active():
            return original_execute(self, *args, **options)

    BaseCommand.execute = execute
