"""One day per test, when a run crosses midnight (0.120.1).

A full run takes long enough to cross midnight in the community's time zone
(05:00 UTC in winter). Three ways that broke a run (0.115.0's first CI run,
2026-12-16, 04:58-05:00 UTC):

* a test that started at 23:59 and finished at 00:00 built a date before
  midnight and checked it after (``days_ago(10)`` gave two different days);
* a world shared by many tests (the persona world, a module's world) was built
  on one day and a later test read "today" on the next;
* the demo seed took long enough that its first half was on one day and its
  second on the next (an approval stamped after midnight, a check issued on the
  day the seed began).

So the root ``conftest.py`` puts every test that starts in the last
``LAST_STRETCH`` of a day back to the start of that stretch (``one_day``): the
test, its function fixtures and the code they call stay on that day, the clock
ticking. A shared world is built inside ``one_day`` too, and records the moment
it was ready (``ready``); the tests that use it run ``at`` that moment, ticking,
when the date has moved on since, or when their own clock was put back to before
it: the world's rows are then never in a test's future (0.154.0's CI run at
11:50 PM: a phone added "later than now" could not sign in, and an email of
"later" news was not sent; catch-up #447). The database's own clock is not moved; the
largest gap this makes is ``LAST_STRETCH`` (the root conftest's ``fixed_day``
and module ``TODAY`` already move the clock further).

Never a skip: every test still runs and asserts what it did."""

from __future__ import annotations

import contextlib
import datetime

# Longer than any one test, the demo seed or a shared world's build takes.
LAST_STRETCH = datetime.timedelta(minutes=30)


def _stretch_start(day: datetime.date):
    from django.utils import timezone

    midnight = datetime.datetime.combine(
        day + datetime.timedelta(days=1), datetime.time(0), tzinfo=timezone.get_current_timezone()
    )
    return midnight - LAST_STRETCH


@contextlib.contextmanager
def one_day():
    """Inside, the clock stays on today's date for at least ``LAST_STRETCH``:
    begun in the day's last stretch, it is put back to the stretch's start."""
    from django.utils import timezone

    now = timezone.localtime()
    start = _stretch_start(now.date())
    if now < start:
        yield
        return
    import time_machine

    with time_machine.travel(start, tick=True):
        yield


def ready() -> datetime.datetime:
    """The moment a shared world is built (read last, inside ``one_day``)."""
    from django.utils import timezone

    return timezone.localtime()


@contextlib.contextmanager
def at(moment: datetime.datetime | None):
    """Inside, the clock is on ``moment``'s day and not before it: unchanged when
    it is already so, otherwise moved to ``moment`` itself (and ticking), so a
    test sees the world as it was built, never a day later and never before the
    world's own rows were written."""
    from django.utils import timezone

    if moment is None or (
        timezone.localdate() == timezone.localdate(moment) and timezone.now() >= moment
    ):
        yield
        return
    import time_machine

    with time_machine.travel(moment, tick=True):
        yield
