"""D-FAILED-WORK (owner 2026-12-25): what the portal does by itself and could not finish is
tried again where that is safe, and otherwise told to the board once, with what to do."""

from __future__ import annotations

import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import BoardNotice
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import background, failed_work, features, my_items, restored
from core.failed_work_kinds import AGAIN, RUNS
from core.models import (
    AlertState,
    BackgroundRun,
    ChainEpoch,
    FailedWork,
    Heartbeat,
    HostTask,
    UpdateStatus,
)
from core.page_search import page_names
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

State = FailedWork.State
SECRET = "tok_should_never_show_1234"  # nosec B105 - a made-up value that must not show
# A Wednesday, 2 PM in the community (daytime), well away from any clock change.
NOON = datetime.datetime(2027, 1, 13, 14, 0, tzinfo=ZoneInfo("America/New_York"))
NIGHT = NOON.replace(hour=2)


def _ago(now=NOON, **kw):
    return now - datetime.timedelta(**kw)


@pytest.fixture(autouse=True)
def _quiet_start():
    with connection.cursor() as cur:
        cur.execute("DELETE FROM procrastinate_periodic_defers")
        cur.execute("DELETE FROM procrastinate_events")
        cur.execute("DELETE FROM procrastinate_jobs")
    Heartbeat.objects.create(name=failed_work.SINCE_BEAT, at=_ago(days=30))


@pytest.fixture
def president():
    return make_member(board=True)


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def _sql(sql, params=()):
    with connection.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def _event(job_id, kind, at):
    _sql(
        "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
        [job_id, kind, at],
    )


def _job(task, status="failed", *events, lock=None, worker=None):
    [(job_id,)] = _sql(
        "INSERT INTO procrastinate_jobs (queue_name, task_name, args, status, queueing_lock, "
        "worker_id) VALUES ('maintenance', %s, %s::jsonb, %s, %s, %s) RETURNING id",
        [task, f'{{"token": "{SECRET}"}}', status, lock, worker],
    )
    _sql("DELETE FROM procrastinate_events WHERE job_id = %s", [job_id])
    for kind, at in events:
        _event(job_id, kind, at)
    return job_id


def _status(job_id):
    return failed_work._job_status(job_id)


def _again(job_id):
    """The run started in place of a failed one: a new job with the same arguments."""
    found = _sql(
        "SELECT n.id FROM procrastinate_jobs n JOIN procrastinate_jobs o ON o.id = %s "
        "AND n.task_name = o.task_name AND n.args = o.args AND n.id > o.id "
        "WHERE n.status = 'todo'",
        [job_id],
    )
    assert _status(job_id) == "failed" and len(found) < 2
    return found[0][0] if found else None


def _ends(job_id, status, at):
    """The worker ran the job again and it ended so."""
    _sql("UPDATE procrastinate_jobs SET status = %s WHERE id = %s", [status, job_id])
    _sql("DELETE FROM procrastinate_events WHERE job_id = %s AND at > %s", [job_id, at])
    _event(job_id, status, at)


# --- Trying again ---------------------------------------------------------------------------


def test_a_failed_job_is_run_again_by_itself_and_nobody_is_bothered(president):
    job = _job("ledger.tasks.late_fees", "failed", ("failed", _ago(minutes=2)))
    failed_work.sweep(NOON)
    row = FailedWork.objects.get()
    assert (row.key, row.state, row.count) == ("late_fees", State.TRYING, 1)
    assert row.next_try_at == _ago(minutes=2) + failed_work.WAITS[0]
    assert not _again(job)
    later = NOON + datetime.timedelta(minutes=10)
    failed_work.sweep(later)
    _ends(_again(job), "succeeded", later + datetime.timedelta(minutes=1))
    failed_work.sweep(later + datetime.timedelta(minutes=5))
    row.refresh_from_db()
    assert (row.state, row.how, row.told_at) == (State.DONE, "again", None)
    assert not BoardNotice.objects.exists()


def test_after_three_more_tries_the_board_is_told_once(
    president, django_capture_on_commit_callbacks
):
    now = NOON
    job = _job("ledger.tasks.late_fees", "failed", ("failed", now))
    with django_capture_on_commit_callbacks(execute=True):
        for wait in failed_work.WAITS:
            failed_work.sweep(now)
            assert not BoardNotice.objects.exists()
            now += wait
            failed_work.sweep(now)
            job = _again(job)
            _ends(job, "failed", now + datetime.timedelta(seconds=1))
            now += datetime.timedelta(minutes=1)
        failed_work.sweep(now)
        failed_work.sweep(now + datetime.timedelta(hours=3))
    row = FailedWork.objects.get()
    assert (row.state, row.count, row.tries) == (State.OPEN, 4, 3)
    assert BoardNotice.objects.count() == 1
    [message] = [m for m in mail.outbox if president.email in m.to]
    assert "Late fees: did not finish" in message.subject
    assert "Late fees were not charged." in message.body and "Run it again" in message.body
    assert reverse("failed_work") in message.body
    assert SECRET not in message.body and "ledger.tasks" not in message.body


def test_what_writes_to_people_waits_for_the_day():
    job = _job("comms.tasks.weekly_digest", "failed", ("failed", _ago(NIGHT, minutes=30)))
    failed_work.sweep(NIGHT)
    assert not _again(job)
    failed_work.sweep(NIGHT.replace(hour=9))
    assert _again(job)


def test_a_later_scheduled_run_that_works_ends_the_trouble(president):
    _job("ledger.tasks.late_fees", "failed", ("failed", _ago(minutes=2)))
    failed_work.sweep(NOON)
    after = NOON + datetime.timedelta(minutes=4)
    _job("ledger.tasks.late_fees", "succeeded", ("succeeded", after))
    failed_work.sweep(NOON + datetime.timedelta(minutes=5))
    row = FailedWork.objects.get()
    assert (row.state, row.how) == (State.DONE, "scheduled")


def test_a_failure_the_next_run_already_made_good_is_not_counted():
    _job("ledger.tasks.late_fees", "failed", ("failed", _ago(hours=3)))
    _job("ledger.tasks.late_fees", "succeeded", ("succeeded", _ago(hours=1)))
    failed_work.sweep(NOON)
    assert not FailedWork.objects.exists()


def test_a_frequent_job_is_told_only_when_it_lasts(president):
    for minutes in (20, 15, 10):
        _job("payments.tasks.autopay", "failed", ("failed", _ago(minutes=minutes)))
    failed_work.sweep(NOON)
    assert FailedWork.objects.get().state == State.TRYING
    later = NOON + datetime.timedelta(hours=1)
    _job("payments.tasks.autopay", "failed", ("failed", later))
    failed_work.sweep(later)
    row = FailedWork.objects.get()
    assert (row.state, row.count) == (State.OPEN, 4)
    # Its money must not be told a day later in a digest.
    assert BoardNotice.objects.get().due_on == timezone.localdate(later)
    assert not failed_work.can_run(row)


def test_a_covered_job_is_left_to_the_one_that_picks_it_up():
    _job("comms.tasks.send_texts", "failed", ("failed", _ago(minutes=5)))
    failed_work.sweep(NOON)
    assert not FailedWork.objects.exists()


def test_two_single_jobs_are_two_troubles():
    for _ in range(2):
        _job("arc.tasks.send_arc_decision_email", "failed", ("failed", _ago(minutes=5)))
    failed_work.sweep(NOON)
    assert FailedWork.objects.count() == 2


def test_an_announcement_nobody_can_continue_is_never_emailed_again(president):
    job = _job("comms.tasks.email_committee_announcement", "failed", ("failed", _ago(minutes=5)))
    failed_work.sweep(NOON)
    failed_work.sweep(NOON + datetime.timedelta(days=1))
    assert not _again(job)
    row = FailedWork.objects.get()
    assert row.state == State.OPEN and not failed_work.can_run(row)
    with pytest.raises(failed_work.CannotRun):
        failed_work.press(president, row.pk)


def test_an_announcements_email_goes_on_with_those_who_miss_it():
    job = _job("comms.tasks.email_announcement", "failed", ("failed", _ago(minutes=20)))
    failed_work.sweep(NIGHT.replace(day=14))  # it writes to people: not at night
    assert not _again(job)
    failed_work.sweep(NOON + datetime.timedelta(days=1))
    assert _again(job) and FailedWork.objects.get().state == State.TRYING


def test_the_same_run_waiting_already_is_not_started_twice():
    job = _job("ledger.tasks.late_fees", "failed", ("failed", _ago(minutes=30)), lock="late_fees")
    waiting = _job("ledger.tasks.late_fees", "todo", lock="late_fees")
    failed_work.sweep(NOON)
    assert (_status(job), _status(waiting)) == ("failed", "todo")
    row = FailedWork.objects.get()
    assert row.tries == 0 and row.next_try_at == NOON + failed_work.BLOCKED_WAIT
    failed_work.sweep(NOON + datetime.timedelta(hours=3))  # it still waits: a person looks
    row.refresh_from_db()
    assert row.state == State.OPEN


def test_a_single_job_run_again_stays_one_trouble():
    first = _job("arc.tasks.send_arc_decision_email", "failed", ("failed", _ago(minutes=20)))
    failed_work.sweep(NOON)
    second = _again(first)
    _ends(second, "failed", NOON + datetime.timedelta(minutes=1))
    failed_work.sweep(NOON + datetime.timedelta(minutes=5))
    row = FailedWork.objects.get()
    assert (row.count, row.ref, row.tries) == (2, second, 1)
    failed_work.sweep(NOON + datetime.timedelta(hours=1))
    _ends(_again(second), "succeeded", NOON + datetime.timedelta(minutes=61))
    failed_work.sweep(NOON + datetime.timedelta(minutes=65))
    failed_work.sweep(NOON + datetime.timedelta(minutes=70))
    row = FailedWork.objects.get()  # the two that failed are no troubles of their own
    assert (row.state, row.how) == (State.DONE, "again")


def test_a_job_long_gone_says_to_do_it_from_its_page(president):
    row = _open("send_arc_decision_email", key="send_arc_decision_email:999999", ref=999999)
    [item] = failed_work.shown(president, NOON)["open"]
    assert item.row == row and not item.can_run
    assert "too long ago" in item.step and "Dealt with" in item.step


def test_failures_from_before_the_watch_began_stay_quiet():
    Heartbeat.objects.filter(name=failed_work.SINCE_BEAT).delete()
    _job("comms.tasks.email_committee_announcement", "failed", ("failed", _ago(minutes=5)))
    failed_work.sweep(NOON)
    assert not FailedWork.objects.exists()


# --- Cut off, and never started -------------------------------------------------------------


def test_a_job_whose_worker_died_is_freed_and_run_again():
    # The database's own clock says when it ended, so this test uses it too.
    now = timezone.now()
    [(alive,)] = _sql(
        "INSERT INTO procrastinate_workers (last_heartbeat) VALUES (%s) RETURNING id", [now]
    )
    old = ("started", _ago(now, minutes=30))
    dead = _job("ledger.tasks.file_month_statements", "doing", old)
    running = _job("ledger.tasks.anomaly_checks", "doing", old, worker=alive)
    young = _job("ledger.tasks.late_fees", "doing", ("started", _ago(now, minutes=2)))
    failed_work.sweep(now)
    assert (_status(running), _status(young)) == ("doing", "doing")
    row = FailedWork.objects.get()
    assert row.key == f"file_month_statements:{dead}" and _again(dead)


def test_a_job_cut_off_before_the_watch_began_is_freed_and_left_alone():
    now = timezone.now()
    Heartbeat.objects.filter(name=failed_work.SINCE_BEAT).update(at=_ago(now, hours=1))
    dead = _job("ledger.tasks.send_statement_emails", "doing", ("started", _ago(now, days=40)))
    failed_work.sweep(now)
    failed_work.sweep(now + datetime.timedelta(minutes=5))
    assert _status(dead) == "failed" and not FailedWork.objects.exists()


def _ran(task, at, periodic_id=""):
    _sql(
        "INSERT INTO procrastinate_periodic_defers (task_name, periodic_id, defer_timestamp) "
        "VALUES (%s, %s, %s)",
        [task, periodic_id, int(at.timestamp())],
    )


def _waiting(task):
    return _sql("SELECT args FROM procrastinate_jobs WHERE task_name = %s", [task])


def test_a_monthly_run_the_server_slept_through_starts_late_and_once(president):
    task = "ledger.tasks.monthly_assessments"
    due = datetime.datetime(2027, 1, 1, 5, 23, tzinfo=ZoneInfo("America/New_York"))
    _ran(task, due.replace(year=2026, month=12))
    now = due + datetime.timedelta(minutes=10)
    failed_work.sweep(now)
    assert not _waiting(task)  # the scheduler's own ten minutes
    now = due + datetime.timedelta(days=2)
    failed_work.sweep(now)
    failed_work.sweep(now + datetime.timedelta(minutes=5))
    [(args,)] = _waiting(task)
    assert str(int(due.timestamp())) in str(args)
    row = FailedWork.objects.get()
    assert (row.state, row.how, row.first_at) == (State.DONE, "late", due)
    assert not BoardNotice.objects.exists()


def test_a_monthly_run_behind_an_older_one_starts_once_that_one_is_done():
    task = "comms.tasks.weekly_digest"
    pt = next(p for (name, _id), p in failed_work._registry().items() if name == task)
    key, stamp = (task, ""), int(NOON.timestamp())
    older = _job(task, "todo", lock="weekly_digest")
    assert not failed_work._start_scheduled(pt, key, stamp)
    assert not _sql("SELECT id FROM procrastinate_periodic_defers")  # nothing says it ran
    _sql("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = %s RETURNING id", [older])
    assert failed_work._start_scheduled(pt, key, stamp)
    assert not failed_work._start_scheduled(pt, key, stamp)


@pytest.mark.parametrize(
    ("last", "now", "starts"),
    [
        (_ago(days=2), NOON, True),
        (NOON.replace(hour=9, minute=19), NOON, False),  # today's ran
        (NOON.replace(hour=8, minute=0), NOON, False),  # its time was moved today
        (_ago(days=2), NOON.replace(hour=5), False),  # today's comes soon
    ],
)
def test_a_daily_run_starts_late_only_when_it_was_missed(last, now, starts):
    _ran("core.tasks.emergency_sheet_reminder", last)  # daily at 9:19 AM
    failed_work.sweep(now)
    assert bool(_waiting("core.tasks.emergency_sheet_reminder")) is starts


@pytest.mark.parametrize("day", [14, 15, 18])  # Thursday, Friday, the Monday after
def test_a_weekday_run_starts_late_on_any_weekday(day):
    due = NOON.replace(day=day, hour=9)
    _ran("comms.tasks.owner_notices", due - datetime.timedelta(days=3 if day == 18 else 1))
    failed_work.sweep(due.replace(hour=11))
    assert _waiting("comms.tasks.owner_notices")


def test_a_job_that_never_ran_here_is_not_late():
    failed_work.sweep(NOON)
    assert _sql("SELECT count(*) FROM procrastinate_jobs") == [(0,)]


# --- After a restore ------------------------------------------------------------------------


def test_after_a_restore_nothing_runs_again_without_a_person(president):
    ChainEpoch.objects.create(epoch="e" * 32, reason="restore", started_at=_ago(minutes=30))
    job = _job("ledger.tasks.send_statement_emails", "failed", ("failed", _ago(hours=2)))
    _ran("ledger.tasks.late_fees", _ago(days=2))
    failed_work.sweep(NOON)
    failed_work.sweep(NOON + datetime.timedelta(hours=2))
    assert not _again(job) and not _waiting("ledger.tasks.late_fees")
    row = FailedWork.objects.get()
    assert row.state == State.OPEN and BoardNotice.objects.count() == 1
    failed_work.press(president, row.pk)
    assert _again(job)


def test_after_a_restore_the_page_says_to_look_first(president):
    ChainEpoch.objects.create(epoch="e" * 32, reason="restore", started_at=timezone.now())
    row = _open()
    step = failed_work._step(row, failed_work.work_of(row))
    assert "Check first" in step and "charged twice" not in step


def test_nothing_runs_again_while_the_jobs_wait_for_the_payments_since_a_backup(president):
    """However long ago the restore was: the job would skip its work and count as done."""
    restored.mark("2027-01-08T0715Z")
    job = _job("ledger.tasks.late_fees", "failed", ("failed", _ago(hours=2)))
    _ran("ledger.tasks.anomaly_checks", _ago(days=2))
    failed_work.sweep(NOON)
    row = FailedWork.objects.get()
    assert row.state == State.OPEN and not _waiting("ledger.tasks.anomaly_checks")
    with pytest.raises(failed_work.CannotRun, match="restored from a backup"):
        failed_work.press(president, row.pk)
    assert not _again(job)
    restored.resume()
    failed_work.press(president, row.pk)
    assert _again(job)


def test_what_waited_for_its_next_try_waits_for_a_person_after_a_restore(president):
    old = _job("ledger.tasks.late_fees", "failed", ("failed", _ago(minutes=2)))
    failed_work.sweep(NOON)
    ChainEpoch.objects.create(epoch="e" * 32, reason="restore", started_at=NOON)
    new = _job("ledger.tasks.anomaly_checks", "failed", ("failed", NOON))  # after it
    failed_work.sweep(NOON + datetime.timedelta(minutes=30))
    assert not _again(old) and not _again(new)
    assert set(FailedWork.objects.values_list("state", flat=True)) == {State.OPEN}


# --- Page work, server tasks, checks --------------------------------------------------------


def _page_run(kind, by, error=background.GENERAL_FAILURE, **kw):
    return BackgroundRun.objects.create(
        kind=kind,
        key=f"{kind}:{kw.pop('key', '1')}",
        requested_by=by,
        state=BackgroundRun.State.FAILED,
        error=error,
        finished_at=kw.pop("at", _ago(minutes=5)),
        params={"page": "/finance/"},
        **kw,
    )


def test_page_work_owners_wait_for_is_run_again_and_told(president):
    run = _page_run("ledger.opening_statements", president)
    failed_work.sweep(NOON)
    failed_work.sweep(NOON + datetime.timedelta(minutes=10))
    run.refresh_from_db()
    row = FailedWork.objects.get()
    assert (run.state, row.state, row.only_for) == ("queued", State.TRYING, None)
    BackgroundRun.objects.filter(pk=run.pk).update(state="done")
    failed_work.sweep(NOON + datetime.timedelta(minutes=20))
    row.refresh_from_db()
    assert (row.state, row.how) == (State.DONE, "again")


def test_page_work_only_one_person_waits_for_is_theirs_alone(president, sysadmin):
    other = make_member(board=True)
    _page_run("ledger.bank_statement_read", other)
    FailedWork.objects.create(
        source="run",
        key="999",
        name="ledger.bank_statement_read",
        ref=BackgroundRun.objects.get().pk,
        state=State.OPEN,
        first_at=NOON,
        last_at=NOON,
        only_for=other,
    )
    title = failed_work.title(FailedWork.objects.get(key="999"))
    assert title in [i.title for i in failed_work.board_items(other)]
    assert failed_work.board_items(president) == []
    assert failed_work.tell(NOON) == 0
    page = _client(president).get(reverse("failed_work")).content.decode()
    assert title not in page


def test_a_reason_in_words_stays_on_the_page_it_belongs_to(president):
    _page_run("ledger.bank_statement_read", president, error="That file is not a statement.")
    failed_work.sweep(NOON)
    assert not FailedWork.objects.exists()


def test_a_second_try_that_ends_with_a_reason_is_told(president):
    run = _page_run("documents.added_read", president)
    failed_work.sweep(NOON)
    failed_work.sweep(NOON + datetime.timedelta(minutes=10))
    later = NOON + datetime.timedelta(minutes=12)
    BackgroundRun.objects.filter(pk=run.pk).update(
        state="failed", error="Choose the year first.", finished_at=later
    )
    failed_work.sweep(later + datetime.timedelta(minutes=1))
    assert FailedWork.objects.get().state == State.OPEN


def _server(kind, state, at, by=None):
    return HostTask.objects.create(
        kind=kind,
        state=state,
        finished_at=at,
        requested_by=by,
        requested_by_user_id=by.pk if by else None,
    )


def test_a_failed_scheduled_backup_is_asked_for_again(president, monkeypatch):
    monkeypatch.setattr("core.host_tasks.agent_ok", lambda now: True)
    _server("backup", "failed", _ago(minutes=15))
    failed_work.sweep(NOON)
    again = HostTask.objects.get(state="requested")
    assert (again.kind, again.requested_by) == ("backup", None)
    HostTask.objects.filter(pk=again.pk).update(
        state="succeeded", finished_at=NOON + datetime.timedelta(minutes=3)
    )
    failed_work.sweep(NOON + datetime.timedelta(minutes=5))
    assert FailedWork.objects.get().how == "again"
    assert not BoardNotice.objects.exists()


def test_a_backup_that_keeps_failing_is_told_after_three_more_tries(president, monkeypatch):
    monkeypatch.setattr("core.host_tasks.agent_ok", lambda now: True)
    now = NOON
    _server("backup", "failed", now)
    for wait in failed_work.WAITS:
        failed_work.sweep(now)
        now += wait
        failed_work.sweep(now)
        again = HostTask.objects.filter(state="requested")
        assert again.count() == 1 and not BoardNotice.objects.exists()
        again.update(state="failed", finished_at=now + datetime.timedelta(seconds=1))
        now += datetime.timedelta(minutes=1)
    failed_work.sweep(now)
    failed_work.sweep(now + datetime.timedelta(days=1))
    row = FailedWork.objects.get()
    assert (row.state, row.tries) == (State.OPEN, 3)
    assert not HostTask.objects.filter(state="requested").exists()
    assert row.told_at or row.own


def test_a_failed_update_is_told_and_a_restore_is_not_told_twice(president):
    _server("restore_backup", "failed", _ago(days=2), president)
    UpdateStatus.objects.create(state="failed", state_changed_at=_ago(minutes=5), message="No")
    failed_work.sweep(NOON)
    notice = BoardNotice.objects.get()
    assert "Installing the portal update" in notice.subject
    assert "goes on with the version it had" in notice.body and "estore" not in notice.body


def test_a_check_that_fails_long_enough_is_told_and_ends_by_itself(president):
    state = AlertState.objects.create(name="email", failing=True, since=_ago(hours=1))
    failed_work.sweep(NOON)
    assert not FailedWork.objects.exists()
    failed_work.sweep(NOON + datetime.timedelta(hours=1))
    assert [i.title for i in failed_work.board_items(president)] == ["The portal can't send email"]
    AlertState.objects.filter(pk=state.pk).update(failing=False, since=None)
    failed_work.sweep(NOON + datetime.timedelta(hours=2))
    assert FailedWork.objects.get().how == "passed" and not failed_work.board_items(president)


def test_a_dead_worker_is_told_from_the_web_side(president, django_capture_on_commit_callbacks):
    Heartbeat.objects.update_or_create(
        name="worker", defaults={"at": timezone.now() - datetime.timedelta(hours=2)}
    )
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(CommandError):
        call_command("health_check", "--alert")
    assert FailedWork.objects.get(source="check", key="worker").told_at
    assert any("background work has stopped" in m.subject for m in mail.outbox)


# --- Telling, and the page ------------------------------------------------------------------


def _open(name="late_fees", **kw):
    ref = _job("ledger.tasks.late_fees", "failed", ("failed", _ago()))
    fields = {"first_at": _ago(), "last_at": _ago(), "state": State.OPEN, "ref": ref, **kw}
    key = fields.pop("key", name)
    return FailedWork.objects.create(source="job", key=key, name=name, **fields)


def test_many_at_once_are_one_email_an_hour_apart(president):
    for n in range(12):
        _open(key=f"late_fees:{n}")
    assert failed_work.tell(NOON) == 12
    notice = BoardNotice.objects.get()
    assert "12 things" in notice.subject and "And 2 more" in notice.body
    _open(key="late_fees:99")
    assert failed_work.tell(NOON + datetime.timedelta(minutes=30)) == 0
    assert failed_work.tell(NOON + datetime.timedelta(minutes=61)) == 1
    [item] = failed_work.board_items(president)
    assert "13 things" in item.title


def test_what_tells_the_board_itself_is_not_told_twice(president):
    _open("monthly_assessments")
    assert failed_work.tell(NOON) == 0 and failed_work.board_items(president) == []


def _client(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.mark.parametrize("who", ["president", "sysadmin"])
def test_the_page_runs_it_again_and_says_so_in_the_log(who, request):
    user = request.getfixturevalue(who)
    row = _open()
    client = _client(user)
    page = client.get(reverse("failed_work")).content.decode()
    assert "Late fees: did not finish" in page and "Run it again" in page
    assert SECRET not in page
    # The job's own name is for the sysadmin.
    assert ("Technical: job late_fees" in page) is (who == "sysadmin")
    client.post(reverse("failed_work"), {"row": row.pk, "do": "again"})
    row.refresh_from_db()
    assert row.state == State.TRYING and _status(row.ref) == "todo"
    event = AuditEvent.objects.get(action="system.failed_work_again")
    assert event.metadata == {"source": "job", "work": "late_fees"}
    # A second press finds it running.
    client.post(reverse("failed_work"), {"row": row.pk, "do": "again"})
    assert AuditEvent.objects.filter(action="system.failed_work_again").count() == 1


def test_a_press_that_fails_again_comes_straight_back_without_another_email(president):
    row = _open(told_at=_ago(hours=5))
    row = failed_work.press(president, row.pk)
    _ends(row.ref, "failed", NOON + datetime.timedelta(minutes=1))
    failed_work.sweep(NOON + datetime.timedelta(minutes=5))
    row.refresh_from_db()
    assert row.state == State.OPEN and row.next_try_at is None
    assert not BoardNotice.objects.exists()


def test_dealt_with_takes_it_off_until_it_fails_again(president):
    row = _open()
    _client(president).post(reverse("failed_work"), {"row": row.pk, "do": "close"})
    row.refresh_from_db()
    assert (row.state, row.ended_by) == (State.CLOSED, president)
    assert AuditEvent.objects.filter(action="system.failed_work_closed").count() == 1
    failed_work.sweep(NOON)
    assert not failed_work.board_items(president)
    later = NOON + datetime.timedelta(minutes=5)
    _job("ledger.tasks.late_fees", "failed", ("failed", later))
    failed_work.sweep(later)
    assert FailedWork.objects.filter(state=State.TRYING).count() == 1


def test_dealt_with_ends_a_single_job_that_was_run_again(president):
    first = _job("arc.tasks.send_arc_decision_email", "failed", ("failed", _ago(minutes=20)))
    failed_work.sweep(NOON)
    row = FailedWork.objects.get()
    assert row.ref != first and _status(row.ref) == "todo"
    _sql("UPDATE procrastinate_jobs SET status = 'failed' WHERE id = %s", [row.ref])
    _event(row.ref, "failed", NOON + datetime.timedelta(minutes=1))
    later = NOON + datetime.timedelta(minutes=5)
    failed_work.sweep(later)
    failed_work.close(president, row.pk)
    failed_work.sweep(later + datetime.timedelta(hours=1))
    assert FailedWork.objects.get().state == State.CLOSED


@pytest.mark.parametrize("roles", [[], [Role.MANAGER], [Role.AUDITOR], [Role.ARC_REVIEWER]])
def test_nobody_else_sees_or_runs_it(roles):
    user = make_member(lots=[LotFactory()], roles=roles)
    row = _open()
    client = _client(user)
    assert client.get(reverse("failed_work")).status_code == 403
    assert client.post(reverse("failed_work"), {"row": row.pk}).status_code == 403
    for act in (failed_work.press, failed_work.close):
        with pytest.raises(PermissionDenied):
            act(user, row.pk)
    assert _status(row.ref) == "failed" and failed_work.board_items(user) == []


@pytest.mark.parametrize("value", ["", "x", "9" * 40, "²", "0"])
def test_a_made_up_row_is_refused_plainly(president, value):
    response = _client(president).post(reverse("failed_work"), {"row": value}, follow=True)
    assert response.status_code == 200 and "Nothing to run again here" in response.content.decode()


def test_the_page_links_to_no_page_that_is_switched_off(president):
    assert "signatures" in page_names(president)
    features.set_feature("esign", False, actor=SYSTEM)
    assert "signatures" not in page_names(president)


def test_my_items_leads_to_the_page(president):
    _open()
    [item] = [i for i in my_items.items_for(president) if i.url == reverse("failed_work")]
    assert item.tone == "danger" and item.detail == "Late fees were not charged."


def test_running_page_work_again_never_gives_a_new_right(president, sysadmin):
    run = _page_run("ledger.opening_statements", president)
    assert RUNS[run.kind].mode == AGAIN
    assert background.again(run.pk, actor=sysadmin)
    run.refresh_from_db()
    assert run.requested_by == president and run.state == "queued"
    assert not background.again(run.pk)


def test_one_broken_step_does_not_stop_the_rest(monkeypatch, president):
    def broken(*args):
        raise RuntimeError("no")

    monkeypatch.setattr(failed_work, "collect_runs", broken)
    _job("comms.tasks.email_committee_announcement", "failed", ("failed", _ago(minutes=5)))
    with pytest.raises(RuntimeError):
        failed_work.sweep(NOON)
    assert BoardNotice.objects.count() == 1


def test_the_parts_of_a_job_all_run_and_it_still_ends_as_failed():
    done = []

    def broken():
        raise OSError("first")

    with pytest.raises(OSError, match="first"):
        failed_work.run_all((broken, lambda: done.append(1), lambda: done.append(2)))
    assert done == [1, 2] and failed_work.run_all((lambda: 3, lambda: 4)) == [3, 4]


@pytest.mark.parametrize(
    ("task", "first", "later"),
    [
        (
            "arc.tasks.arc_approval_reminders",
            "arc.approval_notice.run_reminders",
            ("arc.appeals.run_reminders", "arc.completion.run_reminders"),
        ),
        (
            "documents.tasks.esign_daily",
            "documents.esign.complete_due",
            ("documents.esign.standing_sweep", "documents.esign.send_reminders"),
        ),
        (
            "payments.tasks.daily_sync",
            "payments.sync.poll_recorded",
            ("payments.sync.sync_balance", "payments.sync.reconcile"),
        ),
    ],
)
def test_a_job_made_of_parts_does_the_others_when_one_breaks(monkeypatch, task, first, later):
    from django.utils.module_loading import import_string

    ran = []
    monkeypatch.setattr(first, _raise)
    for name in later:
        monkeypatch.setattr(name, lambda name=name: ran.append(name) or 0)
    monkeypatch.setattr("core.environment.paused", lambda name: False)
    with pytest.raises(OSError):
        import_string(task)(timestamp=0)
    assert ran == list(later)


def _raise(*args, **kw):
    raise OSError("broken")


def test_an_audit_export_that_was_not_built_ends_as_failed(monkeypatch):
    from types import SimpleNamespace

    from ledger import tasks

    monkeypatch.setattr("ledger.models.AuditExport.objects", mock.MagicMock(), raising=False)
    monkeypatch.setattr("ledger.books.audit_export.build", lambda e: SimpleNamespace(ok=False))
    with pytest.raises(RuntimeError, match="not built"):
        tasks.build_audit_export(1)


@pytest.mark.parametrize(
    ("trouble", "title", "hours"),
    [
        ("backups", "Backups are not being made", 2),
        ("backups_offsite", "Backups are kept only on the portal's own server", 24),
        ("backups_drill", "It is time to test that a backup can be restored", 24),
    ],
)
def test_the_board_is_told_what_is_wrong_with_the_backups(
    president, monkeypatch, trouble, title, hours
):
    """0.229.0 (#830): a restore test that is due never says that entries could be lost."""
    monkeypatch.setattr("core.health.backup_trouble", lambda: trouble)
    AlertState.objects.create(name="backups", failing=True, since=_ago())
    failed_work.sweep(NOON + datetime.timedelta(hours=hours, minutes=-1))
    assert not FailedWork.objects.exists()
    failed_work.sweep(NOON + datetime.timedelta(hours=hours))
    assert [i.title for i in failed_work.board_items(president)] == [title]


def test_backups_that_start_again_leave_only_what_is_still_missing(president, monkeypatch):
    AlertState.objects.create(name="backups", failing=True, since=_ago(days=2))
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups")
    failed_work.sweep(NOON)
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups_offsite")
    failed_work.sweep(NOON + datetime.timedelta(hours=1))
    assert FailedWork.objects.get(key="backups").how == "passed"
    titles = [i.title for i in failed_work.board_items(president)]
    assert titles == ["Backups are kept only on the portal's own server"]


def test_which_of_the_three_fails_the_backups_check(settings, monkeypatch):
    from core import health, offsite

    settings.DEPLOYMENT_STAGE = "production"
    now = timezone.now()
    assert health.backup_trouble() == health.NO_BACKUP
    Heartbeat.objects.create(name="backup_local", at=now)
    monkeypatch.setattr(offsite, "configured", lambda: False)
    assert health.backup_trouble() == health.NO_OFFSITE
    monkeypatch.setattr(offsite, "configured", lambda: True)
    assert health.backup_trouble() == health.NO_OFFSITE  # set up, but no copy yet
    Heartbeat.objects.create(name="backup_offsite", at=now)
    assert health.backup_trouble() == health.NO_DRILL
    Heartbeat.objects.create(name="restore_drill", at=now)
    assert health.backup_trouble() == "" and health._backups()[0]


def test_a_backup_trouble_a_person_closed_stays_closed(president, monkeypatch):
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups_drill")
    AlertState.objects.create(name="backups", failing=True, since=_ago(days=2))
    failed_work.sweep(NOON)
    row = FailedWork.objects.get()
    failed_work.close(president, row.pk)
    failed_work.sweep(NOON + datetime.timedelta(days=3))
    assert not failed_work.board_items(president) and FailedWork.objects.count() == 1
    # A late backup only hides the drill that is still due: it stays closed.
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups")
    failed_work.sweep(NOON + datetime.timedelta(days=4))
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups_drill")
    failed_work.sweep(NOON + datetime.timedelta(days=6))
    assert FailedWork.objects.filter(key="backups_drill").count() == 1


def test_a_closed_backup_trouble_that_ended_and_came_back_is_told_again(president, monkeypatch):
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups")
    AlertState.objects.create(name="backups", failing=True, since=_ago(days=2))
    failed_work.sweep(NOON)
    failed_work.close(president, FailedWork.objects.get(key="backups").pk)
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups_drill")
    failed_work.sweep(NOON + datetime.timedelta(days=1))  # backups run again
    monkeypatch.setattr("core.health.backup_trouble", lambda: "backups")
    failed_work.sweep(NOON + datetime.timedelta(days=9))
    assert FailedWork.objects.filter(key="backups").count() == 2
