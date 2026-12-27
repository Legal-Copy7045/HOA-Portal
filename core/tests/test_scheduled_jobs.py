"""Scheduled jobs and restarts (D-JOB-TIMES, owner 2026-12-26): one page with every job and
its time, changed there; a restart window no job falls in; no restart cuts a job off."""

from __future__ import annotations

import datetime
import html
import importlib
import os
import shutil
import subprocess  # nosec B404
import zoneinfo
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import IntegrityError, connection
from django.urls import reverse
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.periodic import PeriodicDeferrer

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import backup_schedule, failed_work, host_tasks, job_times, restart_window, schedule
from core.models import Heartbeat, HostTask, JobTime, PortalPresence, RestartWindow, UpdateStatus
from core.tests.script_env import script_env

pytestmark = pytest.mark.django_db
NY = zoneinfo.ZoneInfo("America/New_York")
T = datetime.time
MONTHLY = ("ledger.tasks.monthly_assessments", "")
POC = Path("infra/poc")
BASH = shutil.which("bash")


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture(autouse=True)
def _registry_as_written():
    registry = app.periodic_registry.periodic_tasks
    before = dict(registry)
    yield
    registry.clear()
    registry.update(before)


# Loaded before a test here stops the clock: it keeps the "now" of its first import, so a
# stopped one stayed in it, and what later tests cached had always expired.
importlib.import_module("django.core.cache.backends.db")


def _at(monkeypatch, year, month, day, hour=12, minute=0):
    now = datetime.datetime(year, month, day, hour, minute, tzinfo=NY)
    monkeypatch.setattr(timezone, "now", lambda: now.astimezone(datetime.UTC))
    monkeypatch.setattr("core.schedule.time.time", now.timestamp)
    return now


def _window(**changes):
    values = {"start": T(1, 0), "end": T(2, 0), "software_day": 6, "when_needed": False}
    return {**values, **changes}


# --- Every job is on the page, inside its limits ----------


def test_every_job_with_one_time_a_day_has_limits_and_no_name_is_made_up():
    """A new daily job: give it a group in core.job_times.JOBS (and its order, if it has one)."""
    assert set(job_times.JOBS) == set(job_times._usual())
    assert {job.group for job in job_times.JOBS.values()} == {key for key, _t in job_times.GROUPS}


def test_the_usual_times_keep_every_rule_and_the_usual_window_is_free():
    times = job_times.in_force()
    for name, at in times.items():
        job = job_times.JOBS[name]
        assert job.earliest <= at <= job.latest, name
        assert not job_times._order_problem(name, at, times), name
    assert restart_window._in_the_way(restart_window.current()) == []


def test_the_page_lists_every_job_for_the_board_and_offers_changes_to_sysadmins(client, admin):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    board = html.unescape(client.get(reverse("scheduled_jobs")).content.decode())
    client.force_login(admin)
    page = html.unescape(client.get(reverse("scheduled_jobs")).content.decode())
    for shown in (board, page):
        for name in job_times.JOBS:
            assert f'data-testid="job-{name}"' in shown, name
        for title, often in job_times.fixed():
            assert title in shown and often in shown
        posting = shown.split('data-testid="job-monthly_assessments"')[1].split("</tr>")[0]
        assert "5:23 AM" in posting and "The 1st of each month" in posting
        assert "1:00 AM to 2:00 AM" in shown and "Every day at 2:30 AM" in shown
    assert reverse("job_time", args=["late_fees"]) in page
    assert reverse("job_time", args=["late_fees"]) not in board
    assert reverse("restart_window") in page and reverse("restart_window") not in board


@pytest.mark.parametrize("who", ["board", "manager", "auditor", "owner"])
def test_only_a_sysadmin_changes_a_time_or_the_window(client, who):
    user = {
        "board": lambda: make_member(board=True, lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
        "owner": lambda: make_member(lots=[LotFactory()]),
    }[who]()
    client.force_login(user)
    for url, data in (
        (reverse("job_time", args=["late_fees"]), {"run_at": "12:30"}),
        (reverse("restart_window"), {"start": "01:00", "end": "02:00", "software_day": "6"}),
    ):
        assert client.get(url).status_code == 403
        assert client.post(url, data).status_code == 403
    if who != "board":
        assert client.get(reverse("scheduled_jobs")).status_code == 403
    from core.policy import PermissionDenied

    with pytest.raises(PermissionDenied):
        job_times.save(user, "late_fees", T(12, 30))
    with pytest.raises(PermissionDenied):
        restart_window.save(user, **_window())
    assert not JobTime.objects.exists()


# --- Changing a time ----------


def test_a_new_time_counts_from_tomorrow_and_is_audited(client, admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10)
    client.force_login(admin)
    url = reverse("job_time", args=["monthly_assessments"])
    assert "Between 12:15 AM and 8:00 AM" in client.get(url).content.decode()
    assert client.post(url, {"run_at": "06:30"}).status_code == 302
    row = JobTime.objects.get()
    assert (row.run_at, row.before_at) == (T(6, 30), T(5, 23))
    assert row.starts_on == datetime.date(2027, 3, 11) and row.updated_by == admin
    assert job_times.time_of("monthly_assessments") == T(5, 23)
    assert job_times.time_of("monthly_assessments", row.starts_on) == T(6, 30)
    page = html.unescape(client.get(reverse("scheduled_jobs")).content.decode())
    assert "6:30 AM from tomorrow" in page and "Usually 5:23 AM." in page
    assert "Next Apr 1, 6:30 AM" in page
    event = AuditEvent.objects.get(action="system.job_time_saved")
    assert event.metadata == {
        "job": "monthly_assessments",
        "from": "05:23",
        "to": "06:30",
        "usual": False,
    }
    # And back.
    assert client.post(url, {"do": "usual"}).status_code == 302
    assert job_times.coming()["monthly_assessments"] == T(5, 23)


@pytest.mark.parametrize(
    ("name", "at", "words"),
    [
        ("monthly_assessments", T(9, 0), "Pick a time from 12:15 AM to 8:00 AM"),
        ("weekly_digest", T(3, 0), "it stays in the daytime"),
        ("monthly_assessments", T(7, 30), "has to run after this"),
        ("late_fees", T(10, 0), "“The bank feed” has to run first"),
        ("record_chain_nightly", T(1, 30), "that hour comes twice"),
        ("monthly_assessments", T(6, 50), "by 30 minutes or more"),
        ("autopay", T(3, 0), "has no time to change"),
    ],
)
def test_a_time_that_breaks_a_rule_is_refused_with_the_reason(admin, name, at, words):
    with pytest.raises(job_times.TimeRefused, match=words):
        job_times.save(admin, name, at)
    assert not JobTime.objects.exists()


def test_a_job_can_not_move_into_a_moved_window(admin):
    restart_window.save(admin, **_window(start=T(23, 0), end=T(23, 40)))
    with pytest.raises(job_times.TimeRefused, match="The restart window is 11:00 PM to 11:40 PM"):
        job_times.save(admin, "growth_snapshot", T(23, 10))


def test_the_page_says_why_a_time_is_refused(client, admin):
    client.force_login(admin)
    url = reverse("job_time", args=["late_fees"])
    page = client.post(url, {"run_at": "10:00"})
    assert page.status_code == 400 and "has to run first" in html.unescape(page.content.decode())
    assert client.post(url, {"run_at": "noon"}).status_code == 400
    assert client.get(reverse("job_time", args=["made_up"])).status_code == 404
    assert client.get(reverse("job_time", args=["autopay"])).status_code == 404


# --- The worker ----------


def _fires(deferrer, now) -> list[int]:
    return [at for pt, at in deferrer.get_previous_tasks(now.timestamp()) if _key(pt) == DAILY]


def _key(pt):
    return (pt.task.name, pt.periodic_id)


DAILY = ("core.tasks.purge_server_errors", "")


def _marks() -> set[int]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT defer_timestamp FROM procrastinate_periodic_defers WHERE task_name = %s",
            [DAILY[0]],
        )
        return {row[0] for row in cur.fetchall()}


@pytest.mark.parametrize("to", [T(0, 30), T(23, 30)])
def test_a_moved_job_runs_exactly_once_on_each_day(admin, monkeypatch, to):
    """Whichever way it moves: the old time on the day of the change, the new one after."""
    day = _at(monkeypatch, 2027, 3, 10, 0, 1)
    schedule.apply()
    deferrer, ran = PeriodicDeferrer(app.periodic_registry), []
    now = day
    while now < day + datetime.timedelta(days=3):
        _at(monkeypatch, now.year, now.month, now.day, now.hour, now.minute)
        if now == day + datetime.timedelta(hours=2):
            job_times.save(admin, "purge_server_errors", to)
        schedule.apply()
        done = _marks()  # the scheduler itself skips a time that is marked
        ran += [at for at in _fires(deferrer, now) if at not in done]
        now += datetime.timedelta(minutes=5)
    times = [datetime.datetime.fromtimestamp(at, NY) for at in ran]
    assert [(t.day, t.time()) for t in times] == [(10, T(3, 23)), (11, to), (12, to)]


def test_a_moved_job_is_not_started_late_by_the_failed_work_sweep(admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10)
    job_times.save(admin, "summarise_background_day", T(23, 0))
    with connection.cursor() as cur:  # it ran at its usual time that day
        cur.execute(
            "INSERT INTO procrastinate_periodic_defers (task_name, periodic_id, defer_timestamp) "
            "VALUES ('audit.tasks.summarise_background_day', '', %s)",
            [int(datetime.datetime(2027, 3, 10, 0, 21, tzinfo=NY).timestamp())],
        )
    now = _at(monkeypatch, 2027, 3, 11, 0, 20)
    schedule.apply()
    assert failed_work.start_late(now) == 0


def test_the_worker_starts_with_the_saved_times_even_without_a_database(monkeypatch):
    from django.core.management import call_command
    from django.db import OperationalError

    ran = []
    monkeypatch.setattr(
        "core.management.commands.run_worker.call_command", lambda *a, **k: ran.append(a)
    )
    # Never the real watch: it could end the tests' own process.
    monkeypatch.setattr("core.worker_watch.start", lambda: None)
    JobTime.objects.create(
        name="monthly_assessments",
        run_at=T(6, 30),
        before_at=T(5, 23),
        starts_on=datetime.date(2026, 1, 1),
    )
    call_command("run_worker", "--concurrency", "3")
    assert app.periodic_registry.periodic_tasks[MONTHLY].cron == "30 6 1 * *"
    assert ran == [("procrastinate", "worker", "--concurrency", "3")]

    def broken():
        raise OperationalError("away")

    monkeypatch.setattr(schedule, "apply", broken)
    call_command("run_worker")
    assert len(ran) == 2
    assert "manage.py run_worker" in Path("docker/entrypoint.sh").read_text()


def test_the_heartbeat_applies_a_change_and_keeps_the_zone_for_the_server(monkeypatch):
    from core.tasks import worker_heartbeat

    monkeypatch.setattr("core.heartbeat_ping.ping", lambda: None)
    JobTime.objects.create(
        name="monthly_assessments",
        run_at=T(6, 30),
        before_at=T(5, 23),
        starts_on=datetime.date(2026, 1, 1),
    )
    worker_heartbeat.func(0)
    assert app.periodic_registry.periodic_tasks[MONTHLY].cron == "30 6 1 * *"
    assert RestartWindow.objects.get().zone == "America/New_York"


def test_the_books_follow_a_moved_assessment_posting():
    from ledger import autopost, go_live, services

    first = datetime.date(2027, 5, 1)
    assert timezone.localtime(go_live.monthly_run(first)).time() == T(5, 23)
    assert timezone.localtime(services.auto_post_deadline(first)).time() == T(6, 0)
    JobTime.objects.create(
        name="monthly_assessments",
        run_at=T(7, 0),
        before_at=T(5, 23),
        starts_on=datetime.date(2027, 4, 20),
    )
    JobTime.objects.create(
        name="monthly_assessments_check",
        run_at=T(8, 0),
        before_at=T(7, 15),
        starts_on=datetime.date(2027, 4, 20),
    )
    assert timezone.localtime(go_live.monthly_run(first)).time() == T(7, 0)
    assert timezone.localtime(services.auto_post_deadline(first)).time() == T(7, 30)
    assert autopost.daily_check(first) == T(8, 0)


# --- The restart window ----------


def test_a_window_with_a_job_or_the_backup_in_it_is_refused_by_name(client, admin):
    client.force_login(admin)
    url = reverse("restart_window")
    page = client.post(url, {"start": "05:00", "end": "05:45", "software_day": "6"})
    text = html.unescape(page.content.decode())
    assert page.status_code == 400 and "Posting the monthly assessment (5:23 AM)" in text
    with pytest.raises(restart_window.WindowRefused, match="The backup"):
        restart_window.save(admin, **_window(start=T(2, 0), end=T(2, 35)))
    for start, end in ((T(1, 0), T(1, 10)), (T(22, 0), T(6, 0)), (T(1, 0), T(1, 0))):
        with pytest.raises(restart_window.WindowRefused, match="between 30 minutes and 4 hours"):
            restart_window.save(admin, **_window(start=start, end=end))
    assert not AuditEvent.objects.filter(action="system.restart_window_saved").exists()


def test_a_window_over_midnight_is_saved_audited_and_used_for_tonight(client, admin, monkeypatch):
    client.force_login(admin)
    response = client.post(
        reverse("restart_window"),
        {"start": "23:15", "end": "00:15", "software_day": "2", "when_needed": "on"},
    )
    assert response.status_code == 302
    window = restart_window.current()
    assert window.covers(T(23, 15)) and window.covers(T(0, 14)) and not window.covers(T(0, 15))
    assert AuditEvent.objects.get(action="system.restart_window_saved").metadata == {
        "start": "23:15",
        "end": "00:15",
        "software_day": "Wednesday",
        "when_needed": True,
    }
    now = datetime.datetime(2027, 3, 10, 12, 0, tzinfo=NY)
    assert restart_window.next_start(now) == datetime.datetime(2027, 3, 10, 23, 15, tzinfo=NY)


def test_the_backup_can_not_move_into_the_window(admin):
    values = {"mode": "daily", "local": (7, 4, 12), "offsite": (7, 4, 12), "actor": admin}
    with pytest.raises(backup_schedule.ScheduleError, match="no backup starts in it"):
        backup_schedule.save(run_at=T(1, 30), **values)
    assert backup_schedule.save(run_at=T(2, 0), **values).run_at == T(2, 0)


def _needs_reboot():
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"agent_seen_at": timezone.now(), "host_security": {"reboot": "yes"}}
    )


def _automatic(**changes):
    RestartWindow.objects.create(pk=1, when_needed=True, zone="America/New_York", **changes)


def _job(minutes: int, task="ledger.tasks.monthly_assessments"):
    with connection.cursor() as cur:
        cur.execute(
            "WITH w AS (INSERT INTO procrastinate_workers (last_heartbeat) "
            "VALUES (%s) RETURNING id) "
            "INSERT INTO procrastinate_jobs (task_name, queue_name, status, worker_id) "
            "SELECT %s, 'default', 'doing', id FROM w RETURNING id",
            [timezone.now(), task],
        )
        pk = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, 'started', %s)",
            [pk, timezone.now() - datetime.timedelta(minutes=minutes)],
        )


def test_a_needed_restart_is_made_once_in_the_window_and_audited(monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 1, 5)
    _automatic()
    _needs_reboot()
    assert restart_window.run_if_needed() == "reboot_server"
    task = HostTask.objects.get()
    assert (task.kind, task.state, task.requested_by) == ("reboot_server", "requested", None)
    assert AuditEvent.objects.get(action="system.restart_automatic").metadata == {
        "kind": "reboot_server"
    }
    HostTask.objects.update(state="succeeded")
    assert restart_window.run_if_needed() == ""


@pytest.mark.parametrize(
    "why",
    ["off", "before", "end", "not needed", "someone", "task", "set", "update", "agent", "meeting"],
)
def test_a_needed_restart_waits_when_it_should(monkeypatch, why):
    minute = {"before": (0, 55), "end": (1, 51)}.get(why, (1, 5))
    _at(monkeypatch, 2027, 3, 10, *minute)
    if why != "off":
        _automatic()
    if why != "not needed":
        _needs_reboot()
    if why == "someone":
        user = make_member(lots=[LotFactory()])
        PortalPresence.objects.create(key="k", user=user, role="owner", seen_at=timezone.now())
    if why == "task":
        HostTask.objects.create(kind="backup")
    if why == "set":
        HostTask.objects.create(kind="restart_app", state="scheduled", run_after=timezone.now())
    if why == "update":
        UpdateStatus.objects.update(state="scheduled")
    if why == "agent":
        old = timezone.now() - datetime.timedelta(hours=1)
        UpdateStatus.objects.update(agent_seen_at=old)
    if why == "meeting":
        monkeypatch.setattr("governance.live_meeting.running_now", lambda now=None: True)
    before = HostTask.objects.count()
    assert restart_window.run_if_needed() == ""
    assert HostTask.objects.count() == before


def test_a_hung_job_needs_a_restart_of_the_portal(client, admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 1, 5)
    _automatic()
    UpdateStatus.objects.create(pk=1, agent_seen_at=timezone.now())
    _job(20)
    assert restart_window.needed() is None and restart_window.run_if_needed() == ""
    _job(70, "ledger.tasks.bank_feed_sync")
    client.force_login(admin)
    page = html.unescape(client.get(reverse("scheduled_jobs")).content.decode())
    assert "A restart is needed." in page and "“The bank feed” has run for more than 45" in page
    assert restart_window.run_if_needed() == "restart_app"


# --- A restart lets the running jobs finish ----------


def test_an_automatic_restart_gives_way_and_names_the_portal(client, admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 1, 5)
    _automatic()
    UpdateStatus.objects.create(pk=1, agent_seen_at=timezone.now())
    _job(70)

    def taken(need):
        raise IntegrityError

    with monkeypatch.context() as patch:
        patch.setattr(restart_window, "_ask", taken)
        assert restart_window.run_if_needed() == ""
    assert restart_window.run_if_needed() == "restart_app"
    client.force_login(admin)
    assert "asked by the portal itself" in client.get(reverse("system_restart")).content.decode()


def test_a_waiting_restart_never_starts_after_its_window(admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 1, 30)
    task = HostTask.objects.create(
        kind="reboot_server", state="scheduled", run_after=timezone.now() - timedelta(minutes=30)
    )
    restart_window.run_if_needed()
    task.refresh_from_db()
    assert timezone.localtime(task.run_after).day == 10  # its window is still open
    _at(monkeypatch, 2027, 3, 10, 9, 0)  # the server was off that night
    restart_window.run_if_needed()
    task.refresh_from_db()
    assert task.run_after == datetime.datetime(2027, 3, 11, 1, 0, tzinfo=NY)
    restart_window.save(admin, **_window(start=T(23, 0), end=T(23, 40)))
    task.refresh_from_db()
    assert task.run_after == datetime.datetime(2027, 3, 10, 23, 0, tzinfo=NY)


def test_an_update_set_for_the_window_moves_with_it(admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 20, 0)
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"state": "scheduled", "scheduled_for": restart_window.next_start()}
    )
    restart_window.save(admin, **_window(start=T(23, 0), end=T(23, 40)))
    moved = UpdateStatus.objects.get(pk=1).scheduled_for
    assert moved == datetime.datetime(2027, 3, 10, 23, 0, tzinfo=NY)


def _agent_sql(script: str, first: str) -> str:
    """A statement the server's agent runs, as it is in its script."""
    text = (POC / f"{script}.sh").read_text()
    return _tests_clock(text[text.index(first) :].split("\nSQL", 1)[0])


def _tests_clock(sql: str) -> str:
    """The database keeps its own clock; near midnight the tests' one stands apart from it."""
    return sql.replace("now()", f"'{timezone.now().isoformat()}'::timestamptz")


def _open_window(starts: int, ends: int, zone="America/New_York") -> None:
    """The window from ``starts`` to ``ends`` minutes from now, on the zone's clock."""
    now = timezone.now().astimezone(zoneinfo.ZoneInfo(zone))
    start, end = ((now + timedelta(minutes=m)).time().replace(second=0) for m in (starts, ends))
    RestartWindow.objects.update_or_create(
        pk=1, defaults={"start_at": start, "end_at": end, "zone": zone}
    )


def test_the_agent_starts_a_waiting_restart_only_while_its_window_is_open():
    sql = _agent_sql("host-tasks", "UPDATE core_hosttask SET state = 'requested'")

    def state(minutes):
        HostTask.objects.all().delete()
        late = timezone.now() - timedelta(minutes=minutes)
        task = HostTask.objects.create(kind="reboot_server", state="scheduled", run_after=late)
        with connection.cursor() as cur:
            cur.execute(sql)
        task.refresh_from_db()
        return task.state

    # Nothing saved yet, so no zone: an hour from its start.
    assert (state(-5), state(50), state(70)) == ("scheduled", "requested", "scheduled")
    _open_window(-50, 10)
    assert (state(-5), state(50)) == ("scheduled", "requested")
    assert state(110) == "requested"  # the night the clocks go back: an hour more has passed
    _open_window(-70, -10)
    assert state(70) == "scheduled"
    assert sql.rstrip().endswith("IN ('requested', 'running'));")
    assert "\n   AND state = 'scheduled'\n" in sql  # one canceled meanwhile stays canceled


def test_an_update_whose_window_went_by_waits_for_the_next(monkeypatch):
    text = (POC / "portal-agent.sh").read_text()
    end = text.index("AND state = 'scheduled' AND scheduled_for <= now()")
    sql = text[text.rindex("UPDATE core_updatestatus", 0, end) :].split("\nSQL", 1)[0]
    sql = _tests_clock(sql)
    late = timezone.now() - timedelta(minutes=70)

    def state():
        UpdateStatus.objects.update_or_create(
            pk=1, defaults={"state": "scheduled", "scheduled_for": late}
        )
        with connection.cursor() as cur:
            cur.execute(sql)
        return UpdateStatus.objects.get(pk=1).state

    _open_window(-70, -10)
    assert state() == "scheduled"
    restart_window.run_if_needed()
    assert UpdateStatus.objects.get(pk=1).scheduled_for == restart_window.next_start()
    _open_window(-70, 10)
    assert state() == "requested"


def test_earlier_times_are_kept_for_the_months_they_counted(admin, monkeypatch):
    """A past month's charge is worked out from its time then (ledger.go_live.monthly_run)."""
    for month, day, at in ((3, 10, T(6, 0)), (3, 20, T(6, 30)), (3, 20, T(6, 45)), (4, 5, T(7, 0))):
        _at(monkeypatch, 2027, month, day)
        job_times.save(admin, "monthly_assessments_check", T(7, 45))
        job_times.save(admin, "monthly_assessments", at)

    def on(month, day):
        return job_times.time_of("monthly_assessments", datetime.date(2027, month, day))

    assert [on(3, 1), on(3, 10), on(3, 11), on(3, 20)] == [T(5, 23), T(5, 23), T(6, 0), T(6, 0)]
    assert [on(3, 21), on(4, 5), on(4, 6)] == [T(6, 45), T(6, 45), T(7, 0)]


def test_an_automatic_restart_turned_off_meanwhile_is_not_asked_for(admin, monkeypatch):
    _at(monkeypatch, 2027, 3, 10, 1, 10)
    need = restart_window.Need("restart_app", "A job has hung.")
    restart_window.save(admin, **_window(when_needed=False))
    assert restart_window._ask(need) == ""
    restart_window.save(admin, **_window(when_needed=True))
    _at(monkeypatch, 2027, 3, 10, 2, 10)
    assert restart_window._ask(need) == ""
    assert not HostTask.objects.exists()


def test_a_key_change_holds_saving_longer_than_a_restart_waits():
    from core import credentials

    assert credentials.ROTATING_SECONDS > restart_window.DRAIN_MOST + 10 * 60


def test_a_window_over_midnight_names_its_night(client, admin):
    restart_window.save(admin, **_window(start=T(23, 50), end=T(0, 20)))
    client.force_login(admin)
    page = client.get(reverse("scheduled_jobs")).content.decode()
    assert "Sunday nights, after midnight at 12:05 AM" in page


def test_the_recovery_test_keeps_out_of_the_window(client, admin, monkeypatch):
    from core import dr_test

    monkeypatch.setattr(dr_test, "enabled", lambda: False)  # also while it is off
    with pytest.raises(restart_window.WindowRefused, match="quarterly recovery test"):
        restart_window.save(admin, **_window(start=T(4, 50), end=T(5, 20)))
    monkeypatch.undo()
    with pytest.raises(restart_window.WindowRefused, match="quarterly recovery test \\(5:00 AM\\)"):
        restart_window.save(admin, **_window(start=T(4, 50), end=T(5, 20)))
    client.force_login(admin)
    assert 'data-testid="job-recovery"' in client.get(reverse("scheduled_jobs")).content.decode()


def test_the_last_run_stays_after_the_job_itself_is_removed():
    from audit.models import WorkerDay

    at = timezone.now() - datetime.timedelta(days=20)
    WorkerDay.objects.create(day=at.date(), task="monthly_assessments", runs=1, first_at=at)
    assert job_times.rows()["monthly_assessments"].last == at


def test_the_worker_is_not_called_silent_while_a_restart_waits():
    from core import health

    Heartbeat.objects.create(name="worker", at=timezone.now() - timedelta(minutes=26))
    assert health._worker()[0] is False
    restart_window.note_drain()
    assert health._worker()[0] is True
    Heartbeat.objects.filter(name="worker").update(at=timezone.now() - timedelta(minutes=45))
    assert health._worker()[0] is False


def test_the_server_is_told_how_long_to_wait(capsys):
    from django.core.management import call_command

    def seconds():
        call_command("worker_drain_seconds")
        return capsys.readouterr().out.strip()

    assert seconds() == "1200"  # an idle one stops at once; a job may begin just now
    _job(60)  # hung: not waited for, but another may begin beside it
    assert seconds() == "300" and restart_window.running_words() == []
    _job(5)
    assert seconds() == "1200"
    assert restart_window.running_words() == ["Posting the monthly assessment"]


def test_restart_the_portal_can_wait_for_the_window_and_be_canceled(client, admin):
    client.force_login(admin)
    url = reverse("system_restart")
    confirm = {"confirm": host_tasks.RESTART_CONFIRM_VALUE}
    page = html.unescape(client.get(url).content.decode())
    assert "In the next restart window" in page and "No background job is running now" in page
    client.post(url, {**confirm, "when": "window"})
    task = HostTask.objects.get()
    assert task.state == "scheduled" and task.run_after == restart_window.next_start()
    assert host_tasks.last_restart() is None  # no wait of ten minutes before one now
    assert 'data-testid="restart-scheduled"' in client.get(url).content.decode()
    assert 'data-testid="restart-waiting"' in client.get(reverse("scheduled_jobs")).content.decode()
    again = client.post(url, {**confirm, "when": "window"}, follow=True).content.decode()
    assert "already set for the restart window" in again
    client.post(url, {"action": "cancel"})
    task.refresh_from_db()
    assert (task.state, task.summary) == ("refused", "Canceled.")
    assert AuditEvent.objects.filter(action="system.task_decided").count() == 1
    client.post(url, {**confirm, "when": "now"})
    assert HostTask.objects.filter(state="requested").count() == 1
    assert client.post(url, {**confirm, "when": "later"}).status_code == 404


def _lib(tmp_path, commands: str, docker: str) -> str:
    """Run lib.sh's functions with a docker that writes down what it is asked."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text(f'#!/usr/bin/env bash\necho "$*" >>"{tmp_path}/log"\n{docker}\n')
    fake.chmod(0o755)
    out = subprocess.run(  # noqa: S603  # nosec B603
        [
            BASH,
            "-c",
            f"set -euo pipefail; source {POC}/lib.sh; COMPOSE=(docker compose); {commands}",
        ],
        env=script_env(
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOA_WORKER_DRAINED": str(tmp_path / "drained"),
                "HOA_RESTORE_MARKER": str(tmp_path / "half"),
            }
        ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    log = tmp_path / "log"
    text = log.read_text() if log.exists() else ""
    log.unlink(missing_ok=True)
    return text


@pytest.mark.parametrize(("said", "wait"), [("1200", 1200), ("30", 30), ("", 600), ("99999", 600)])
def test_the_worker_is_stopped_only_after_its_jobs_and_started_again(tmp_path, said, wait):
    docker = (
        f'case "$*" in *"ps -q worker") echo abc123;; *worker_drain_seconds) echo {said};; esac'
    )
    log = _lib(tmp_path, "drain_worker", docker)
    assert f"compose stop -t {wait} worker" in log
    assert (tmp_path / "drained").exists()  # until it runs again, whatever happens to the caller
    assert "compose start worker" in _lib(tmp_path, "resume_worker", docker)
    assert not (tmp_path / "drained").exists()
    assert _lib(tmp_path, "resume_worker", docker) == ""


def test_a_worker_that_does_not_run_or_start_is_handled(tmp_path):
    assert "stop" not in _lib(tmp_path, "drain_worker", "true")
    assert not (tmp_path / "drained").exists()
    (tmp_path / "drained").touch()
    _lib(tmp_path, "resume_worker || true", 'case "$*" in *start*) exit 1;; esac')
    assert (tmp_path / "drained").exists()  # the agent tries again
    (tmp_path / "half").touch()
    assert _lib(tmp_path, "resume_worker", "true") == ""  # never on a half-restored database


def test_the_agent_leaves_a_worker_alone_while_its_script_is_at_it(tmp_path):
    marker = tmp_path / "drained"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    marker.write_text(f"{os.getpid()} {boot}\n")
    assert _lib(tmp_path, "resume_left_worker", "true") == "" and marker.exists()
    marker.write_text(f"{os.getpid()} 0-0\n")  # the server restarted since
    assert "start worker" in _lib(tmp_path, "resume_left_worker", "true")
    marker.touch()  # one left empty
    assert "start worker" in _lib(tmp_path, "resume_left_worker", "true")


def test_every_restart_of_the_server_side_waits_for_the_jobs():
    restart, start, reboot, updates, agent = (
        (POC / f"{name}.sh").read_text()
        for name in (
            "restart-portal",
            "start-portal",
            "reboot-server",
            "host-updates",
            "portal-agent",
        )
    )
    assert restart.index("\ndrain_worker\n") < restart.index("restart web worker")
    assert start.index("  drain_worker\n") < start.index('"${COMPOSE[@]}" down')
    for name in ("server-secrets", "make-production", "set-portal-address", "set-smtp2go"):
        text = (POC / f"{name}.sh").read_text()
        assert text.index("  drain_worker") < text.index("web worker") < text.index("resume_worker")
    assert start.index("\ndrain_worker\n") < start.index('"${COMPOSE[@]}" up -d --remove-orphans')
    after = reboot[
        reboot.index("    with_worker drain_worker\n") :
    ]  # then once more: is one running?
    assert after.index('[ -n "$(busy)" ] || break') < after.index("    with_worker resume_worker\n")
    assert after.index("    with_worker resume_worker\n") < after.index("exec systemctl reboot")
    secrets = (POC / "server-secrets.sh").read_text()
    rotate = secrets[secrets.index("\nrotate_db_password() {") :]
    assert rotate.index("  drain_worker\n") < rotate.index('set_role_password "$app" "$app_old"')
    for name in ("set-ses", "set-smtp2go"):  # a failed start is seen, so the old settings go back
        assert "web worker >/dev/null || return 1\n" in (POC / f"{name}.sh").read_text()
    assert updates.index("|| drain_worker") < updates.index("--only-upgrade")
    assert agent.index("flock -n 9") < agent.index("\nresume_left_worker || true\n")
    assert "stop_grace_period: 2m" in Path("docker-compose.yml").read_text()


# --- The server's own weekly update follows the window ----------


def _timer(tmp_path, *args) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name in ("systemctl", "systemd-analyze", "docker"):
        fails = f'[ ! -e "{tmp_path}/{name}-fails" ]\n'
        (bin_dir / name).write_text(
            f'#!/usr/bin/env bash\necho "{name} $*" >>"{tmp_path}/log"\n{fails}'
        )
        (bin_dir / name).chmod(0o755)
    (tmp_path / "t.timer").touch()
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(POC / "host-updates.sh"), "window", *args],
        env=script_env(
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOST_UPDATES_TEST": "1",
                "HOST_UPDATES_APP_DIR": str(tmp_path),
                "HOST_UPDATES_DIR": str(tmp_path / "state"),
                "HOST_UPDATES_TIMER": str(tmp_path / "t.timer"),
                "HOST_UPDATES_PAUSED": str(tmp_path / "paused"),
                "IMAGE_GUARD_DIR": str(tmp_path / "guard"),
            }
        ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert (result.returncode == 0) != (tmp_path / "systemctl-fails").exists(), result.stderr
    log = tmp_path / "log"
    text = log.read_text() if log.exists() else ""
    log.unlink(missing_ok=True)
    return text


def test_the_weekly_server_update_moves_to_the_window_once(tmp_path):
    log = _timer(tmp_path, "Sun", "01:00", "America/New_York")
    assert "systemctl restart hoa-host-updates.timer" in log
    text = (tmp_path / "t.timer.d" / "window.conf").read_text()
    assert "OnCalendar=\nOnCalendar=Sun *-*-* 01:00:00 America/New_York\n" in text
    assert "Persistent=false" in text  # never a run at once because the new time has passed
    assert "restart" not in _timer(tmp_path, "Sun", "01:00", "America/New_York")
    for bad in (("Sun; id", "01:00", "UTC"), ("Sun", "1:00", "UTC"), ("Sun", "01:00", "../x y")):
        assert "systemctl" not in _timer(tmp_path, *bad)
    assert "01:00:00" in (tmp_path / "t.timer.d" / "window.conf").read_text()
    (tmp_path / "systemctl-fails").touch()  # tried again a minute later
    _timer(tmp_path, "Sun", "02:00", "America/New_York")
    (tmp_path / "systemctl-fails").unlink()
    assert "restart hoa-host" in _timer(tmp_path, "Sun", "02:00", "America/New_York")


@pytest.mark.parametrize(
    ("start", "end", "said"),
    [(T(1, 0), T(2, 0), "Sun 01:30"), (T(23, 45), T(0, 45), "Mon 00:15")],
    ids=["same night", "over midnight"],
)
def test_the_agent_reads_the_middle_of_the_window(start, end, said):
    RestartWindow.objects.create(
        pk=1, start_at=start, end_at=end, software_day=6, zone="America/New_York"
    )
    assert restart_window.current().middle == T(int(said[4:6]), int(said[7:]))
    script = (POC / "portal-agent.sh").read_text()
    query = script.split('WINDOW="$(', 1)[1].split("\n", 1)[1].split("\nSQL", 1)[0]
    with connection.cursor() as cur:
        cur.execute(query.replace("%", "%%"), [])
        assert cur.fetchone()[0] == f"{said} America/New_York"
