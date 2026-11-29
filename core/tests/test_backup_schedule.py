"""Backup schedule and retention (D118): what is kept, what the scheduler asks
for, the page, the agent's command and the failure email."""

from __future__ import annotations

import datetime
import io

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import backup_schedule as bs
from core import host_tasks, task_mail
from core.models import BackupSchedule, HostTask, UpdateStatus

pytestmark = pytest.mark.django_db


def stamp(day: datetime.date, hhmm="0230") -> str:
    return f"{day:%Y-%m-%d}T{hhmm}Z"


def days(n: int, start=datetime.date(2027, 6, 30)) -> list[str]:
    return [stamp(start - datetime.timedelta(days=i)) for i in range(n)]


# --- The retention plan -------------------------------------------------------------------


def test_plan_keeps_daily_weekly_and_monthly_and_removes_the_rest():
    stamps = days(120)
    keep, remove = bs.plan(stamps, bs.Counts(7, 4, 3))
    assert stamps[0] in keep  # the newest
    assert set(stamps[:7]) <= keep  # the last 7 days
    assert len(keep) < len(stamps) and set(remove) == set(stamps) - keep
    # Weekly and monthly: the newest of each of the recent weeks / months survive.
    assert len([s for s in keep if s not in stamps[:7]]) >= 3
    assert remove == sorted(remove)  # oldest first


def test_the_newest_backup_is_never_removed_even_with_tiny_counts():
    stamps = days(10)
    keep, remove = bs.plan(stamps, bs.Counts(1, 0, 0))
    assert keep == {stamps[0]} and stamps[0] not in remove


def test_safety_backups_and_legal_hold_dates_are_never_removed():
    stamps = days(60)
    old_safety = stamps[50]
    held_since = datetime.date(2027, 5, 20)
    keep, remove = bs.plan(
        stamps, bs.Counts(2, 0, 0), kept_marked=frozenset({old_safety}), hold_since=held_since
    )
    assert old_safety in keep
    assert all(bs.stamp_date(s) >= held_since for s in stamps if s in keep and s != old_safety)
    assert not [s for s in remove if bs.stamp_date(s) >= held_since]


def test_two_backups_in_one_day_keep_the_newest_of_that_day():
    stamps = [stamp(datetime.date(2027, 6, 30), "2230"), stamp(datetime.date(2027, 6, 30), "0230")]
    keep, remove = bs.plan(stamps, bs.Counts(1, 0, 0))
    assert keep == {stamps[0]} and remove == [stamps[1]]


def test_nothing_is_removed_while_a_restore_runs():
    HostTask.objects.create(kind=HostTask.Kind.RESTORE_BACKUP, state="running")
    assert bs.plan_for("local", days(40)) == []


def test_a_legal_hold_protects_recent_backups(monkeypatch):
    monkeypatch.setattr(bs, "hold_since", lambda: datetime.date(2027, 6, 1))
    removed = bs.plan_for("local", days(40))
    assert all(bs.stamp_date(s) < datetime.date(2027, 6, 1) for s in removed)


def test_the_plan_command_reads_stamps_and_prints_only_removals(monkeypatch):
    BackupSchedule.objects.update_or_create(
        pk=1, defaults={"local_daily": 2, "local_weekly": 0, "local_monthly": 0}
    )
    stamps = days(5)
    lines = "\n".join([f"{stamps[4]} kept", *stamps[:4], "not-a-stamp; rm -rf /"])
    monkeypatch.setattr("sys.stdin", io.StringIO(lines))
    out = io.StringIO()
    call_command("backup_prune_plan", "--where", "local", stdout=out)
    printed = out.getvalue().split()
    assert set(printed) == {stamps[2], stamps[3]}  # newest 2 kept, the safety backup kept
    assert all(len(p) == 16 for p in printed)


# --- Settings -----------------------------------------------------------------------------


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def test_defaults_are_seven_four_twelve():
    s = BackupSchedule.get()
    assert (s.local_daily, s.local_weekly, s.local_monthly) == (7, 4, 12)
    assert (s.offsite_daily, s.offsite_weekly, s.offsite_monthly) == (7, 4, 12)
    assert s.mode == "daily" and s.run_at == datetime.time(2, 30)


def test_only_sysadmins_save_and_the_save_is_validated_and_audited(sysadmin):
    from audit.models import AuditEvent

    owner = make_member(lots=[LotFactory()])
    with pytest.raises(PermissionDenied):
        bs.save(
            mode="daily",
            run_at=datetime.time(3, 0),
            local=(7, 4, 12),
            offsite=(7, 4, 12),
            actor=owner,
        )
    with pytest.raises(bs.ScheduleError):
        bs.save(
            mode="daily",
            run_at=datetime.time(3, 0),
            local=(0, 4, 12),
            offsite=(7, 4, 12),
            actor=sysadmin,
        )
    with pytest.raises(bs.ScheduleError):
        bs.save(
            mode="daily",
            run_at=datetime.time(3, 0),
            local=(7, 4, 12),
            offsite=(7, "x", 12),
            actor=sysadmin,
        )
    s = bs.save(
        mode="off",
        run_at=datetime.time(4, 15),
        local=(5, 2, 6),
        offsite=(10, 0, 24),
        actor=sysadmin,
    )
    assert (s.mode, s.local_weekly, s.offsite_monthly) == ("off", 2, 24)
    event = AuditEvent.objects.get(action="system.backup_schedule_saved")
    assert event.metadata["local"] == "5/2/6" and event.metadata["run_at"] == "04:15"


def test_the_page_shows_next_run_last_result_and_what_is_kept_and_saves(client, sysadmin):
    UpdateStatus.get()
    client.force_login(sysadmin)
    page = client.get(reverse("backup_schedule"))
    body = page.content.decode()
    assert page.status_code == 200
    assert "Next scheduled run" in body and "What is kept now" in body
    assert "7 daily, 4 weekly, 12 monthly" in body
    response = client.post(
        reverse("backup_schedule"),
        {
            "mode": "daily",
            "run_at": "03:10",
            "local_daily": 10,
            "local_weekly": 3,
            "local_monthly": 6,
            "offsite_daily": 14,
            "offsite_weekly": 8,
            "offsite_monthly": 24,
        },
    )
    assert response.status_code == 302
    s = BackupSchedule.get()
    assert s.run_at == datetime.time(3, 10) and s.offsite_daily == 14


def test_the_board_reads_the_page_but_owners_and_others_cannot(client, sysadmin):
    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    client.force_login(board)
    assert client.get(reverse("backup_schedule")).status_code == 200
    assert client.post(reverse("backup_schedule"), {"mode": "off"}).status_code == 403
    client.force_login(owner)
    assert client.get(reverse("backup_schedule")).status_code in (403, 404)


# --- The scheduler -------------------------------------------------------------------------


@pytest.fixture
def agent(db, monkeypatch):
    monkeypatch.setattr(host_tasks, "agent_ok", lambda now=None: True)
    return monkeypatch


def at(hour, minute=0, day=datetime.date(2027, 7, 1)):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))


def test_the_scheduler_asks_for_one_backup_at_the_time(agent):
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    assert bs.run_scheduled(at(2, 0)) == ""  # not yet
    assert bs.run_scheduled(at(2, 35)) == "backup"
    HostTask.objects.update(state="succeeded", finished_at=at(2, 40))
    assert bs.run_scheduled(at(2, 50)) == "prune"  # pruning follows a finished backup
    HostTask.objects.filter(kind="prune_backups").update(state="succeeded", finished_at=at(2, 52))
    assert bs.run_scheduled(at(2, 55)) == ""  # only once a day
    assert HostTask.objects.filter(kind="backup").count() == 1


def test_off_means_no_scheduled_backup(agent):
    BackupSchedule.objects.update_or_create(pk=1, defaults={"mode": "off"})
    assert bs.run_scheduled(at(2, 35)) == ""
    assert not HostTask.objects.exists()


def test_it_waits_while_another_task_is_active_or_the_agent_is_missing(agent):
    HostTask.objects.create(kind=HostTask.Kind.HEALTH_CHECK)
    assert bs.run_scheduled(at(2, 35)) == ""
    HostTask.objects.all().update(state="succeeded", finished_at=at(2, 0))
    agent.setattr(host_tasks, "agent_ok", lambda now=None: False)
    assert bs.run_scheduled(at(2, 35)) == ""


def test_a_backup_that_just_ran_is_not_repeated(agent):
    HostTask.objects.create(
        kind=HostTask.Kind.BACKUP, state="succeeded", finished_at=at(2, 20), requested_by=None
    )
    BackupSchedule.get()
    BackupSchedule.objects.filter(pk=1).update(pruned_after_task_id=10**9)
    assert bs.run_scheduled(at(2, 35)) == ""


def test_next_run_is_tomorrow_once_today_is_done(agent):
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    first = bs.next_run(at(1, 0))
    assert first.date() == datetime.date(2027, 7, 1)
    assert bs.next_run(at(9, 0)).date() == datetime.date(2027, 7, 2)
    BackupSchedule.objects.filter(pk=1).update(mode="off")
    assert bs.next_run(at(1, 0)) is None


# --- Mail on failure only ----------------------------------------------------------------


def test_scheduled_backups_email_the_sysadmins_only_when_they_fail(sysadmin):
    ok = HostTask.objects.create(
        kind=HostTask.Kind.BACKUP, state="succeeded", started_at=at(2, 30), finished_at=at(2, 31)
    )
    assert task_mail.task_finished(ok) == 0
    HostTask.objects.filter(pk=ok.pk).update(state="failed")
    ok.refresh_from_db()
    mail.outbox = []
    assert task_mail.task_finished(ok) >= 1
    assert "Server task failed" in mail.outbox[0].subject


def test_the_prune_task_is_offered_and_the_agent_knows_it():
    assert host_tasks.Kind.PRUNE_BACKUPS in {t.kind for t in host_tasks.TASKS}
    from pathlib import Path

    agent = Path("infra/poc/host-tasks.sh").read_text()
    assert "prune_backups)" in agent and "prune-backups.sh" in agent
    script = Path("infra/poc/prune-backups.sh").read_text()
    assert "backup_prune_plan" in script and "KEEP" in script and "STAMP_RE" in script
    assert 'rm -rf -- "$dir"' in script and '"$stamp" = "$newest"' in script
