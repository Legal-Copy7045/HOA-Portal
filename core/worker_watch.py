"""A background job that hangs never needs a person to restart the worker (D-JOB-FREED).

A job runs in a thread of the worker, and nothing can end a thread that waits for ever: only
the end of the process does. ``start`` runs beside the worker (``manage.py run_worker``) and
looks twice a minute. Once a job has run past its limit (``job_health.limit_minutes``), it

1. asks the worker to stop as any restart does: no new job starts, the running ones finish;
2. ends the process when only hung jobs are left, or after ``restart_window.DRAIN_HUNG``.

Docker starts the worker again within seconds (``restart: unless-stopped``), and
``failed_work.release_cut_off`` then frees the job and runs it again where that is safe.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time

from django.db import close_old_connections, connection

from core import job_log

logger = logging.getLogger(__name__)

LOOK_EVERY = 30  # seconds
DRAIN_EVERY = 2
_began = time.monotonic()  # when this process did (imported at the worker's start)


def _up_minutes() -> int:
    return int((time.monotonic() - _began) // 60)


def hung_and_running() -> tuple[list[str], list[str]]:
    """The names of this worker's jobs past their limit, and of the others running now. One
    that began before this process is the ended worker's, whose last heartbeat may still be
    fresh: counting it would end the new worker as well. This worker's own heartbeat is not
    asked for: a database outage ends it, and the worker then waits for the hung job to stop."""
    from core import job_health

    up = _up_minutes()
    hung, running = [], []
    for name, minutes in job_health.running(silent_too=True):
        if minutes > up:
            continue
        (hung if job_health.is_hung(name, minutes) else running).append(name)
    return hung, running


def look() -> bool:
    """One look. True once the process was told to end (only a test gets that far)."""
    from core import restart_window

    hung, _running = hung_and_running()
    if not hung:
        return False
    # Ends the process on time even when a question to the database below never returns. The
    # wait is far shorter than the silence the worker's health check allows, so it needs no
    # ``note_drain``, which would also hide for longer that the worker did not come back.
    guard = threading.Timer(restart_window.DRAIN_HUNG, os._exit, [1])
    guard.daemon = True
    guard.start()
    for name in sorted(set(hung)):  # after the timer: Error reports are kept in the database
        logger.warning("worker_watch.hung", extra={"action": name})
    job_log.ended("hung", hung[0])
    os.kill(os.getpid(), signal.SIGTERM)
    until = time.monotonic() + restart_window.DRAIN_HUNG
    while time.monotonic() < until:
        time.sleep(DRAIN_EVERY)
        try:
            if not hung_and_running()[1]:
                break
        except Exception as exc:  # the database is away: wait the whole time
            logger.warning("worker_watch.unread", extra={"error": type(exc).__name__})
            connection.close()
    os._exit(1)
    return True


def _watch() -> None:
    while True:
        time.sleep(LOOK_EVERY)
        try:
            close_old_connections()
            look()
            job_log.seen()
        except Exception as exc:  # the next look tries again
            logger.warning("worker_watch.failed", extra={"error": type(exc).__name__})
            connection.close()


def start() -> threading.Thread:
    thread = threading.Thread(target=_watch, name="worker-watch", daemon=True)
    thread.start()
    return thread
