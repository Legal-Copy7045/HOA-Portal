"""Work that runs on the worker while the page shows its progress (owner,
2026-12-04: "a hung api process or large batch in the background").

A page that starts a batch (many letters, all owners' statements, an
import) or waits on an outside service (Stripe, the bank, Gemini, the
scanner) does not do the work inside the web request. It asks for a run:

    run, created = background.start(
        "ledger.statements", actor=request.user, key="2026-11", params={...}
    )

and shows ``core/_background_status.html`` for it; the browser polls the
status fragment (``static/js/app.js``, ``[data-poll]``) until it finishes.

Rules kept here, so each page does not repeat them:

- One press, one run: ``key`` (a natural key such as the month, or the
  form's one-time token from :func:`form_token`) is unique, so a double
  press or a reload finds the run already asked for instead of a second.
  A run that failed may be started again with the same key (the work is
  written to skip what is already done).
- The work runs as the person who pressed (``run.requested_by``) and each
  service checks the permission again; the page's own checks (fresh second
  factor, two-person rule) stay in the view before :func:`start`.
- After a worker restart the sweep (:func:`resume_stalled`, every five
  minutes) queues a resumable run again, or ends a run that cannot resume
  with a plain message, so nothing stays "running" forever.
- Errors shown to people are plain words (:class:`RunError` carries them);
  anything else is logged by its class only and shown as a general failure.
- ``params`` holds ids and plain choices, never a secret or personal data
  (the job table and this row are readable by maintainers).
"""

from __future__ import annotations

import datetime
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

STALL_MINUTES = 15  # a running run with no progress this long lost its worker
QUEUED_MINUTES = 10  # a queued run whose job is gone this long is queued again
MAX_ATTEMPTS = 3
GENERAL_FAILURE = (
    "Something went wrong on the server, so this did not finish. "
    "Nothing was done twice. Try again in a few minutes; if it keeps "
    "happening, tell the person who looks after the portal."
)
RESTART_FAILURE = (
    "The background worker restarted part way through. What was finished "
    "is kept; press the button again to do the rest."
)


class RunError(Exception):
    """A failure with a message the person can act on (plain words)."""


class TryLater(Exception):
    """An outside service did not take the work: run it again in ``minutes``.
    The work keeps in ``run.params`` what is left (ids only) and how many
    times it has waited; ``done`` starts again from nothing."""

    def __init__(self, message: str, *, minutes: int):
        super().__init__(message)
        self.minutes = minutes


@dataclass(frozen=True)
class Kind:
    name: str
    label: str  # "Posting this month's charges"
    permission: str  # policy action whose holders may watch the run
    func: Callable
    waiting_for: str = ""  # an outside service: "Stripe", "the bank", ...
    resumable: bool = True  # safe to run again after a restart
    # D203: the worker queue and a lock shared by runs that must go one at a
    # time (bulk emails go on the email queue, one batch after another).
    queue: str = ""
    lock: str = ""
    # Carries out what was already approved: it goes on when the login of the
    # person who started it is switched off meanwhile.
    for_portal: bool = False


KINDS: dict[str, Kind] = {}


def register(
    name: str,
    *,
    label: str,
    permission: str,
    waiting_for: str = "",
    resumable: bool = True,
    queue: str = "",
    lock: str = "",
    for_portal: bool = False,
):
    """Register ``func(run, progress)`` as the work for ``name``. It returns
    a plain message (or ``(message, result_url)``) when it finishes."""

    def wrap(func):
        KINDS[name] = Kind(
            name, label, permission, func, waiting_for, resumable, queue, lock, for_portal
        )
        return func

    return wrap


def kind_of(run) -> Kind | None:
    _load()
    return KINDS.get(run.kind)


def _load() -> None:
    """The kinds live with their apps (``<app>/background_kinds.py``)."""
    if getattr(_load, "done", False):
        return
    from importlib import import_module

    from django.apps import apps

    for config in apps.get_app_configs():
        try:
            import_module(f"{config.name}.background_kinds")
        except ModuleNotFoundError as exc:
            if exc.name != f"{config.name}.background_kinds":
                raise
    _load.done = True


# --- Asking -------------------------------------------------------------------------------


def form_token() -> str:
    """A one-time token for a form's hidden ``run_key`` field: the same
    token comes back on a double press or a reload of the POST."""
    return secrets.token_urlsafe(16)


def token_from(request) -> str:
    token = (request.POST.get("run_key") or "").strip()
    if not token or len(token) > 64 or not token.replace("-", "").replace("_", "").isalnum():
        return form_token()
    return token


def start(
    name: str,
    *,
    actor,
    key: str,
    params: dict | None = None,
    total: int = 0,
    page: str = "",
):
    """Ask for a run; returns ``(run, created)``. An existing run with the
    same key is returned unchanged unless it failed, when it is queued again.
    ``page`` is the address of the page that shows the run ("Check again")."""
    from core.models import BackgroundRun

    _load()
    kind = KINDS[name]
    full_key = f"{name}:{key}"[:200]
    with transaction.atomic():
        run, created = BackgroundRun.objects.select_for_update().get_or_create(
            key=full_key,
            defaults={
                "kind": name,
                "requested_by": actor,
                "params": {**(params or {}), "page": page},
                "total": total,
                "step": f"Waiting for {kind.waiting_for}…" if kind.waiting_for else "",
            },
        )
        if not created and run.state == BackgroundRun.State.FAILED:
            run.state = BackgroundRun.State.QUEUED
            run.error = ""
            run.requested_by = actor
            run.updated_at = timezone.now()
            run.finished_at = None
            run.save(update_fields=["state", "error", "requested_by", "updated_at", "finished_at"])
            created = True
        if created:
            transaction.on_commit(lambda: _defer(run.pk))
    return run, created


def again(run_id: int, *, actor=None) -> bool:
    """Queue a run that failed once more (``core.failed_work``): the same work with the same
    ids, which skips what is done. ``actor`` becomes the person it runs as only where they
    could have started it; otherwise it stays the one who did. False: it did not fail."""
    from core import policy
    from core.models import BackgroundRun

    _load()
    with transaction.atomic():
        run = BackgroundRun.objects.select_for_update().filter(pk=run_id).first()
        if run is None or run.state != BackgroundRun.State.FAILED:
            return False
        kind = KINDS.get(run.kind)
        if actor is not None and kind is not None and policy.can(actor, kind.permission):
            run.requested_by = actor
        run.state, run.error, run.attempts = BackgroundRun.State.QUEUED, "", 0
        run.updated_at, run.finished_at = timezone.now(), None
        run.save(
            update_fields=[
                "state",
                "error",
                "attempts",
                "requested_by",
                "updated_at",
                "finished_at",
            ]
        )
        transaction.on_commit(lambda: _defer(run.pk))
    return True


def _defer(run_id: int, *, minutes: int = 0) -> None:
    from core.models import BackgroundRun
    from core.tasks import background_run

    options = {"queueing_lock": f"background-{run_id}"}
    run = BackgroundRun.objects.filter(pk=run_id).only("kind").first()
    kind = KINDS.get(run.kind) if run is not None else None
    if kind is not None and kind.queue:
        options["queue"] = kind.queue
    if kind is not None and kind.lock:
        options["lock"] = kind.lock
    if minutes:
        options["schedule_in"] = {"minutes": minutes}
    job_id = background_run.configure(**options).defer(run_id=run_id)
    BackgroundRun.objects.filter(pk=run_id).update(job_id=job_id)


def active(name: str, key_prefix: str = ""):
    """The run of ``name`` that is waiting or running (for a page that allows
    one at a time), else None."""
    from core.models import BackgroundRun

    qs = BackgroundRun.objects.filter(
        kind=name, state__in=[BackgroundRun.State.QUEUED, BackgroundRun.State.RUNNING]
    )
    if key_prefix:
        qs = qs.filter(key__startswith=f"{name}:{key_prefix}")
    return qs.first()


def latest(name: str, key_prefix: str = ""):
    from core.models import BackgroundRun

    qs = BackgroundRun.objects.filter(kind=name)
    if key_prefix:
        qs = qs.filter(key__startswith=f"{name}:{key_prefix}")
    return qs.first()


def find(name: str, key: str):
    """The run started with exactly ``key`` (``latest`` takes a prefix, where
    "1" also finds "10")."""
    from core.models import BackgroundRun

    return BackgroundRun.objects.filter(kind=name, key=f"{name}:{key}"[:200]).first()


def may_watch(user, run) -> bool:
    from core import policy

    if not getattr(user, "is_authenticated", False):
        return False
    if run.requested_by_id and run.requested_by_id == user.pk:
        return True
    kind = kind_of(run)
    return bool(kind and policy.can(user, kind.permission))


# --- Running (worker) ---------------------------------------------------------------------


class Progress:
    """What the work reports as it goes; each call is saved at once (outside
    the work's own transaction, so the page sees it)."""

    def __init__(self, run):
        self.run = run

    def __call__(self, done: int | None = None, total: int | None = None, step: str = "") -> None:
        from core.models import BackgroundRun

        fields = {"updated_at": timezone.now()}
        if done is not None:
            fields["done"] = max(0, int(done))
            self.run.done = fields["done"]
        if total is not None:
            fields["total"] = max(0, int(total))
            self.run.total = fields["total"]
        if step:
            fields["step"] = step[:200]
            self.run.step = fields["step"]
        BackgroundRun.objects.filter(pk=self.run.pk).update(**fields)

    def waiting(self, service: str) -> None:
        self(step=f"Waiting for {service}…")


def execute(run_id: int) -> str:
    """The worker's side of one run. Returns the state it ended in."""
    from core.models import BackgroundRun

    _load()
    with transaction.atomic():
        run = BackgroundRun.objects.select_for_update().filter(pk=run_id).first()
        if run is None or run.finished:
            return run.state if run else "gone"
        now = timezone.now()
        if run.state == BackgroundRun.State.RUNNING and now - run.updated_at < datetime.timedelta(
            minutes=STALL_MINUTES
        ):
            return run.state  # another worker has it
        kind = KINDS.get(run.kind)
        if kind is None:
            _finish(run, BackgroundRun.State.FAILED, error=GENERAL_FAILURE)
            return run.state
        run.state = BackgroundRun.State.RUNNING
        run.attempts += 1
        run.started_at = run.started_at or now
        run.updated_at = now
        run.save(update_fields=["state", "attempts", "started_at", "updated_at"])
    actor = run.requested_by
    if not kind.for_portal and (actor is None or not actor.is_active):
        _finish(
            run, BackgroundRun.State.FAILED, error="The person who asked can no longer sign in."
        )
        return run.state
    progress = Progress(run)
    try:
        out = kind.func(run, progress)
    except RunError as exc:
        _finish(run, BackgroundRun.State.FAILED, error=str(exc) or GENERAL_FAILURE)
        return run.state
    except TryLater as exc:
        run.state = BackgroundRun.State.QUEUED
        # Waiting is not a lost worker: it never uses up the restarts.
        BackgroundRun.objects.filter(pk=run.pk).update(
            state=run.state, done=0, attempts=0, step=str(exc)[:200], updated_at=timezone.now()
        )
        _defer(run.pk, minutes=exc.minutes)
        return run.state
    except Exception as exc:
        from django.core.exceptions import PermissionDenied

        if isinstance(exc, PermissionDenied):
            _finish(
                run,
                BackgroundRun.State.FAILED,
                error="You are no longer allowed to do this, so it was stopped.",
            )
            return run.state
        logger.error(
            "background run failed: kind=%s run=%s error=%s",
            run.kind,
            run.pk,
            type(exc).__name__,
        )
        _finish(run, BackgroundRun.State.FAILED, error=GENERAL_FAILURE)
        return run.state
    message, url = out if isinstance(out, tuple) else (out or "", "")
    _finish(run, BackgroundRun.State.DONE, message=message, url=url)
    return run.state


def _finish(run, state, *, message: str = "", error: str = "", url: str = "", rows=None) -> bool:
    """``rows``: the run only as it was last seen (default: whatever it is now)."""
    from core.models import BackgroundRun

    now = timezone.now()
    run.state, run.message, run.error = state, message[:300], error[:300]
    run.result_url, run.finished_at, run.updated_at = url[:300], now, now
    if state == BackgroundRun.State.DONE and run.total:
        run.done = run.total
    rows = BackgroundRun.objects.filter(pk=run.pk) if rows is None else rows
    return bool(
        rows.update(
            state=run.state,
            message=run.message,
            error=run.error,
            result_url=run.result_url,
            finished_at=now,
            updated_at=now,
            done=run.done,
        )
    )


def resume_stalled(now: datetime.datetime | None = None) -> int:
    """Queue again the runs a worker restart left behind (resumable kinds),
    or end them with a plain message. Returns how many were touched."""
    from core.models import BackgroundRun

    _load()
    now = now or timezone.now()
    touched = 0
    stalled = BackgroundRun.objects.filter(
        state=BackgroundRun.State.RUNNING,
        updated_at__lt=now - datetime.timedelta(minutes=STALL_MINUTES),
    )
    lost = BackgroundRun.objects.filter(
        state=BackgroundRun.State.QUEUED,
        updated_at__lt=now - datetime.timedelta(minutes=QUEUED_MINUTES),
    )
    for run in list(stalled) + [r for r in lost if not _job_waiting(r)]:
        kind = KINDS.get(run.kind)
        # Only while it is still as it was found: a worker may have finished it since.
        as_seen = BackgroundRun.objects.filter(
            pk=run.pk, state=run.state, updated_at=run.updated_at
        )
        if kind is None or not kind.resumable or run.attempts >= MAX_ATTEMPTS:
            if not _finish(run, BackgroundRun.State.FAILED, error=RESTART_FAILURE, rows=as_seen):
                continue
        else:
            if not as_seen.update(state=BackgroundRun.State.QUEUED, updated_at=now):
                continue
            transaction.on_commit(lambda pk=run.pk: _defer(pk))
        touched += 1
    return touched


def _job_waiting(run) -> bool:
    if not run.job_id:
        return False
    from procrastinate.contrib.django.models import ProcrastinateJob

    return ProcrastinateJob.objects.filter(pk=run.job_id, status__in=["todo", "doing"]).exists()


# --- Showing ------------------------------------------------------------------------------


SHOWN_HOURS = 24  # a finished run's result stays on its page this long


def shown(run) -> dict | None:
    """The panel's context for ``run`` while it is waiting or running, or for
    a day after it finished (its result or its error), else None."""
    if run is None:
        return None
    if (
        run.finished
        and run.finished_at
        and timezone.now() - run.finished_at > datetime.timedelta(hours=SHOWN_HOURS)
    ):
        return None
    return context(run)


def context(run) -> dict:
    """What ``core/_background_status.html`` needs."""
    from django.urls import reverse

    kind = kind_of(run)
    page = (run.params or {}).get("page") or ""
    here = result_is_page(run.result_url, page)
    return {
        "run": run,
        "run_label": kind.label if kind else "Background work",
        "poll_url": reverse("background_status", args=[run.pk]),
        "waiting_for": kind.waiting_for if kind else "",
        "page_url": page,
        # 0.90.0 bug: a job whose result is the page its card is on (an owner
        # notice's emails, a bank statement read) linked "Open the result" to
        # that same page, so the button did nothing. Its card now says the
        # result is on this page, and a card that finishes while the page is
        # open reloads the page once (static/js/app.js, data-reload).
        "result_link": "" if here else run.result_url,
        "result_here": bool(here and run.result_url),
    }


def result_is_page(result_url: str, page_url: str) -> bool:
    """Is a run's result the page its card is shown on (same path; the query
    and the #part aside)?"""
    from urllib.parse import urlsplit

    if not result_url or not page_url:
        return False
    return urlsplit(result_url).path.rstrip("/") == urlsplit(page_url).path.rstrip("/")
