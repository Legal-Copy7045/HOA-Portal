"""D-JOB-LOG (2026-12-30): the portal keeps how long each background job took, what it said and
why its worker stopped."""

from __future__ import annotations

import datetime
import logging
import sys
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.management import call_command
from django.db import DatabaseError, OperationalError
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django import app

from accounts.tests.test_connector_names import _named
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import failed_work, job_log, job_times, worker_watch
from core.models import JobRun, OpsEvent, WorkerLife

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


@pytest.fixture(autouse=True)
def _as_before():
    defaults, handlers = dict(app.worker_defaults), list(logging.getLogger().handlers)
    yield
    app.worker_defaults.clear()
    app.worker_defaults.update(defaults)
    logging.getLogger().handlers[:] = handlers
    job_log._Listener.fault, job_log._since = "", None


def _run(work, name="ledger.tasks.late_fees", attempts=0):
    job_log.install(app)
    job = SimpleNamespace(task_name=name, attempts=attempts, id=7)
    return job_log.middleware(work, SimpleNamespace(job=job), None)


def _kept(ago=DAY * 0, task="late_fees", outcome="done", **kw):
    kw.setdefault("seconds", 3)
    return JobRun.objects.create(task=task, started_at=timezone.now() - ago, outcome=outcome, **kw)


# --- What a job said ----------------------------------------------------------------------------


def test_a_run_keeps_its_length_its_events_and_its_result():
    def work():
        log = logging.getLogger("ledger.tasks")
        log.info("late_fees.posted", extra={"count": 3, "email": "morgan@example.com"})
        log.warning("Charged Morgan Ellis $25")  # no event name: it could hold anything
        logging.getLogger("urllib3").warning("other.library")
        return {"charged": 3, "skipped": 0, "dry": False}

    logging.getLogger().setLevel(logging.INFO)
    assert _run(work) == {"charged": 3, "skipped": 0, "dry": False}
    run = JobRun.objects.get()
    assert (run.task, run.job_id, run.outcome, run.tries) == ("late_fees", 7, "done", 1)
    assert run.seconds >= 0 and run.took == "under a second"
    assert run.events == "late_fees.posted count=3"
    assert run.said == "charged: 3\nskipped: 0\ndry: no"
    assert run.result == "charged: 3, skipped: 0, dry: no"


@pytest.mark.parametrize(
    ("result", "said"),
    [
        (None, ""),
        (0, "0"),
        (True, "yes"),
        ([1], "1 item"),
        ("sent", "sent"),
        (object(), ""),
    ],
)
def test_a_result_in_words(result, said):
    _run(lambda: result)
    assert JobRun.objects.get().said == said


def test_a_result_loses_keys_and_people_before_it_is_stored():
    member = make_member(lots=[LotFactory(number=12)])
    _named(member, "Tamsin Okonkwo")
    words = "Told Tamsin Okonkwo at tamsin@example.com, SMTP_PASS=hunter2x"
    _run(lambda: {"note": words, words: 1, "password": "orchid\nflower22", "sent": 2})  # nosec B105
    said = JobRun.objects.get().said
    assert said.startswith("note: Told ") and said.endswith("sent: 2")
    for secret in ("Okonkwo", "tamsin@", "hunter2x", "orchid", "flower"):
        assert secret not in said


def test_a_failure_gives_the_class_of_the_error_only():
    def work():
        raise ValueError("Morgan Ellis owes $25")

    with pytest.raises(ValueError, match="owes"):
        _run(work, attempts=2)
    run = JobRun.objects.get()
    assert (run.outcome, run.said, run.tries) == ("failed", "", 3)
    assert run.events == "Ended with ValueError"


def test_a_log_that_cannot_be_kept_never_fails_the_job():
    with mock.patch.object(JobRun.objects, "create", side_effect=DatabaseError):
        assert _run(lambda: 5) == 5
    with mock.patch.object(job_log, "_result", side_effect=RuntimeError):
        assert _run(lambda: 5) == 5
    assert "left out" in JobRun.objects.get().said


def test_a_long_story_keeps_its_end():
    def work():
        for n in range(200):
            logging.getLogger("core.x").info("step.done", extra={"step": f"{'part-' * 9}{n}"})
        raise KeyError

    logging.getLogger().setLevel(logging.INFO)
    with pytest.raises(KeyError):
        _run(work)
    kept = JobRun.objects.get().events
    assert len(kept) <= job_log.MAX_SAID and kept.startswith("step.done ")
    assert kept.endswith("199\nEnded with KeyError")


def test_every_task_keeps_its_own_name():
    from core.job_health import short_name

    names = {short_name(task) for task in app.tasks}
    assert "sweep_secret_choices" in names  # the cleaner hides half of this one
    for name in names:
        job_log._store(name, started_at=timezone.now(), outcome="done")
    assert set(JobRun.objects.values_list("task", flat=True)) == names


def test_a_job_whose_connection_was_lost_is_kept_all_the_same():
    tried = []

    def work():
        tried.append(1)
        if len(tried) == 1:
            raise OperationalError

    gone = mock.Mock(in_atomic_block=False, **{"is_usable.return_value": False})
    with mock.patch.object(job_log, "connection", gone):
        job_log._write(work)
    assert len(tried) == 2 and gone.close.called


def test_a_connection_that_lives_is_never_closed():
    """The hourly look at failed work holds its lock on it."""
    live = mock.Mock(in_atomic_block=False, **{"is_usable.return_value": True})
    work = mock.Mock(side_effect=OperationalError)
    with (
        mock.patch.object(job_log, "connection", live),
        pytest.raises(OperationalError),
    ):
        job_log._write(work)
    assert work.call_count == 1 and not live.close.called


def test_install_goes_inside_what_is_there_once():
    other = object()
    fake = SimpleNamespace(worker_defaults={"task_middleware": [other], "x": 1})
    job_log.install(fake)
    job_log.install(fake)
    assert fake.worker_defaults == {"task_middleware": [other, job_log.middleware], "x": 1}
    listeners = [h for h in logging.getLogger().handlers if isinstance(h, job_log._Listener)]
    assert len(listeners) == 1


def test_the_worker_itself_gets_it():
    """The app the tasks import only stands for the real one, which has to know: set on the
    stand-in, the worker kept nothing (tried with a real worker, 2026-12-30)."""
    from procrastinate.contrib.django import procrastinate_app

    job_log.install(app)
    assert procrastinate_app.current_app is not app
    kept = procrastinate_app.current_app.worker_defaults["task_middleware"]
    assert kept[-1] is job_log.middleware and len(kept) > 1  # inside the connection cleaning


def test_a_run_whose_worker_was_gone_is_kept_as_cut_off():
    started = timezone.now() - DAY
    gone = [(41, "ledger.tasks.late_fees", started, 0)]
    with mock.patch.object(failed_work, "_rows", return_value=gone):
        failed_work.release_cut_off(timezone.now(), timezone.now() - 2 * DAY)
    run = JobRun.objects.get()
    assert (run.outcome, run.job_id, run.started_at, run.took) == ("cut_off", 41, started, "")
    assert run.tries == 1  # Procrastinate counts the finished ones
    with mock.patch.object(failed_work, "_rows", return_value=gone):
        failed_work.release_cut_off(timezone.now(), timezone.now() - 2 * DAY)
    assert JobRun.objects.count() == 1  # the same try is told once


def test_a_run_that_cannot_be_kept_still_frees_its_job():
    gone = [(41, "ledger.tasks.late_fees", timezone.now() - DAY, 0)]
    with (
        mock.patch.object(failed_work, "_rows", return_value=gone),
        mock.patch.object(JobRun.objects, "create", side_effect=OperationalError),
    ):
        assert failed_work.release_cut_off(timezone.now(), timezone.now() - 2 * DAY) == {41}


def test_whether_an_address_has_a_login_is_not_told():
    for name in ("accounts.tasks.send_recovery_link", "accounts.tasks.record_setup_link_request"):
        assert name in app.tasks
        _run(lambda: "unknown", name)
    assert not JobRun.objects.exists()
    with pytest.raises(ValueError, match="x"):
        _run(mock.Mock(side_effect=ValueError("x")), name)
    assert JobRun.objects.get().outcome == "failed"


def test_old_runs_go_and_the_all_day_ones_sooner():
    often = sorted(job_log.often())[0]
    assert often not in job_times.rows() and "late_fees" not in job_log.often()
    stays = {
        _kept(29 * DAY).pk,
        _kept(DAY, often).pk,
        _kept(5 * DAY, often, "failed").pk,
    }
    _kept(31 * DAY)
    _kept(3 * DAY, often)
    assert job_log.purge() == 2
    assert set(JobRun.objects.values_list("pk", flat=True)) == stays


def test_the_nightly_job_removes_them(monkeypatch):
    from core import growth, tasks

    monkeypatch.setattr(growth, "snapshot", lambda: None)
    _kept(31 * DAY)
    tasks.growth_snapshot.func(0)
    assert not JobRun.objects.exists()


# --- The page -----------------------------------------------------------------------------------


def test_the_page_lists_the_latest_runs(client):
    often = sorted(job_log.often())[0]
    _kept(said="3 <b>")
    _kept(DAY, outcome="failed", tries=2, events="Ended with ValueError")
    _kept(task=often, said="quiet")
    client.force_login(make_member(board=True))
    page = client.get(reverse("scheduled_jobs")).content.decode()
    assert page.count('data-testid="job-run"') == 2 and "took 3 seconds" in page
    assert "Result: 3 &lt;b&gt;" in page and "try 2" in page and "quiet" not in page
    assert "ValueError" not in page  # as on Error reports
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("job_time", args=["growth_snapshot"])).content.decode()
    assert "No run is kept yet" in page
    page = client.get(reverse("job_time", args=["late_fees"])).content.decode()
    assert page.count('data-testid="job-run"') == 2 and "Ended with ValueError" in page


# --- Why the worker stopped ---------------------------------------------------------------------


@pytest.fixture
def life(settings):
    settings.APP_RELEASE = "1.2.3"
    job_log.began(now=timezone.now() - DAY)
    assert not OpsEvent.objects.exists()  # the first one has nothing to tell
    WorkerLife.objects.update(last_seen_at=timezone.now() - datetime.timedelta(minutes=3))
    with mock.patch.object(job_log, "_server_started", return_value=timezone.now() - 9 * DAY):
        yield settings


def _told():
    job_log.began()
    event = OpsEvent.objects.get()
    assert event.kind == "jobs" and WorkerLife.objects.get().reason == ""
    return event.state, event.message


def test_a_worker_that_was_asked_to_stop(life):
    job_log.ended("asked")
    state, words = _told()
    assert state == "info" and "asked to stop" in words and "less than a minute" in words


def test_a_worker_that_ended_without_a_word(life):
    state, words = _told()
    assert state == "problem" and "memory" in words and "Away: 3 minutes" in words


def test_an_update(life):
    job_log.ended("asked")
    life.APP_RELEASE = "1.2.4"
    assert _told() == (
        "info",
        "The background worker started again: the portal went from release 1.2.3 to 1.2.4. "
        "Away: less than a minute.",
    )


@pytest.mark.parametrize(("asked", "state"), [(True, "info"), (False, "problem")])
def test_the_server_went_down(life, asked, state):
    if asked:
        job_log.ended("asked")
    job_log._server_started.return_value = timezone.now() + datetime.timedelta(seconds=1)
    got, words = _told()
    assert got == state and "the server" in words


def test_a_hung_job_is_named_and_the_stop_after_it_changes_nothing(life):
    job_log.ended("hung", "helper_weather")
    job_log.ended("asked")
    state, words = _told()
    assert state == "problem" and "Reading the weather" in words


def test_an_error_is_named_by_its_class(life):
    job_log.ended("error", "OperationalError")
    assert "ended with an error (OperationalError)" in _told()[1]


def test_a_restore_is_told_as_one_and_not_as_a_crash(life):
    from audit.models import AuditEvent
    from audit.services import record_event
    from core.restored import MARKED

    record_event(MARKED, metadata={"backup": "2026-12-24T0715Z"})
    assert AuditEvent.objects.filter(action=MARKED).exists()
    state, words = _told()
    assert state == "info" and words.endswith("the portal was restored from a backup.")


def test_a_part_of_the_worker_that_failed_is_no_stop_on_request(life):
    job_log.install(app)
    try:
        raise ConnectionError("db at 10.0.0.1")
    except ConnectionError:
        logging.getLogger("procrastinate.worker").error(
            "Side task", exc_info=True, extra={"action": "side_task_failed"}
        )
    job_log.stopped()
    state, words = _told()
    assert state == "problem" and "an error (ConnectionError)" in words
    job_log.stopped()  # the next one starts afresh
    assert WorkerLife.objects.get().reason == "asked"


def test_a_worker_that_lost_the_database_waits_for_it_to_say_so(life):
    from django.db import transaction

    real, tried = transaction.atomic, []

    def atomic(*args, **kwargs):
        tried.append(1)
        if len(tried) == 1:
            raise OperationalError
        return real(*args, **kwargs)

    with (
        mock.patch.object(job_log.transaction, "atomic", atomic),
        mock.patch.object(job_log.time, "sleep") as slept,
    ):
        job_log.ended("error", "OperationalError")
    assert slept.called and WorkerLife.objects.get().reason == "error"


def test_a_database_that_stays_away_does_not_hold_the_worker(life):
    with (
        mock.patch.object(job_log, "_write", side_effect=OperationalError),
        mock.patch.object(job_log.time, "sleep"),
        mock.patch.object(job_log, "WAIT", 0),
    ):
        job_log.ended("error", "OperationalError")
    assert WorkerLife.objects.get().reason == ""


def test_a_fault_before_the_first_row_is_not_forgotten(life):
    job_log._Listener.fault = "ConnectionError"
    job_log.began()  # again, by the watch: the database was away at the start
    job_log.stopped()
    assert WorkerLife.objects.get().reason == "error"


def test_a_database_away_at_the_start_is_made_up_for(life):
    from core import ops_timeline

    with mock.patch.object(ops_timeline, "record", side_effect=OperationalError):
        job_log.began()
    job_log.ended("error", "OSError")  # not about this row, which is the last worker's
    assert WorkerLife.objects.get().reason == ""
    job_log.seen()
    assert OpsEvent.objects.count() == 1
    job_log.ended("asked")
    assert WorkerLife.objects.get().reason == "asked"


def test_a_stop_the_timeline_could_not_take_is_told_later(life):
    job_log.ended("error", "OSError")
    with mock.patch.object(OpsEvent.objects, "create", side_effect=OperationalError):
        job_log.began()
    started = job_log._since
    assert not OpsEvent.objects.exists() and WorkerLife.objects.get().reason == "error"
    job_log.seen()
    assert WorkerLife.objects.get().started_at == started  # not when it was tried again
    assert "an error (OSError)" in OpsEvent.objects.get().message
    assert WorkerLife.objects.get().reason == ""


def test_a_worker_that_keeps_stopping_is_said_once_an_hour(life):
    _told()
    for _ in range(3):
        job_log.ended("error", "OperationalError")
        job_log.began()
    assert OpsEvent.objects.count() == 1
    job_log.ended("error", "OperationalError")
    job_log.began(now=timezone.now() + datetime.timedelta(hours=2))
    assert OpsEvent.objects.count() == 2


def test_the_server_says_when_it_started():
    started = job_log._server_started()
    assert started is None or started < timezone.now()


def test_the_command_keeps_how_it_ended(monkeypatch):
    monkeypatch.setattr("core.worker_watch.start", lambda: None)
    ran = mock.Mock()
    monkeypatch.setattr("core.management.commands.run_worker.call_command", ran)
    call_command("run_worker")
    assert WorkerLife.objects.get().reason == "asked"
    assert job_log.middleware in app.worker_defaults["task_middleware"]

    def as_procrastinate_does(*_args):
        try:
            raise OSError("secret words")
        except OSError:
            sys.exit(1)

    ran.side_effect = as_procrastinate_does
    with pytest.raises(SystemExit):
        call_command("run_worker")
    kept = WorkerLife.objects.get()
    assert (kept.reason, kept.detail) == ("error", "OSError") and kept.ended_at


def test_the_watch_keeps_the_hung_job_and_when_the_worker_was_seen(monkeypatch):
    job_log.began(now=timezone.now() - DAY)
    rounds = iter([None, SystemExit])
    monkeypatch.setattr(worker_watch.time, "sleep", mock.Mock(side_effect=rounds))
    monkeypatch.setattr(worker_watch, "close_old_connections", lambda: None)
    monkeypatch.setattr(worker_watch, "look", lambda: False)
    with pytest.raises(SystemExit):
        worker_watch._watch()
    assert timezone.now() - WorkerLife.objects.get().last_seen_at < datetime.timedelta(minutes=1)
    monkeypatch.undo()
    with (
        mock.patch.object(worker_watch.os, "kill"),
        mock.patch.object(worker_watch.os, "_exit"),
        mock.patch.object(worker_watch.time, "sleep"),
        mock.patch.object(worker_watch.threading, "Timer"),
        mock.patch.object(worker_watch, "hung_and_running", return_value=(["autopay"], [])),
    ):
        assert worker_watch.look()
    assert WorkerLife.objects.get().detail == "autopay"
