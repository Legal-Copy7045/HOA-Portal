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
from core.child_env import child_env
from core.models import BackupSchedule, HostTask, UpdateStatus

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "server.backups_fewer")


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


def test_tiny_counts_are_raised_to_the_floors():
    # EXP-001: never fewer than 7 daily, 4 weekly, 3 monthly, whatever is saved.
    stamps = days(120)
    keep, remove = bs.plan(stamps, bs.Counts(1, 0, 0))
    assert (keep, remove) == bs.plan(stamps, bs.FLOOR)
    assert set(stamps[:7]) <= keep and stamps[0] not in remove
    months = {bs.stamp_date(s).replace(day=1) for s in keep}
    assert len(months) >= 3
    weeks = {tuple(bs.stamp_date(s).isocalendar())[:2] for s in keep}
    assert len(weeks) >= 4


def test_the_newest_seven_backups_are_always_kept():
    day = datetime.date(2027, 6, 30)
    stamps = [stamp(day, f"{h:02d}00") for h in range(10)]  # ten in one day
    keep, remove = bs.plan(stamps, bs.FLOOR)
    assert keep == set(sorted(stamps, reverse=True)[:7]) and len(remove) == 3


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
    # Past the newest seven, a day keeps only its newest backup.
    stamps = [
        stamp(datetime.date(2027, 6, d), h) for d in (30, 29, 28, 27) for h in ("2230", "0230")
    ]
    keep, remove = bs.plan(stamps, bs.FLOOR)
    assert stamps[6] in keep and remove == [stamps[7]]


def test_nothing_is_removed_while_a_restore_runs():
    HostTask.objects.create(kind=HostTask.Kind.RESTORE_BACKUP, state="running")
    assert bs.plan_for("local", days(40)) == []


def test_a_legal_hold_protects_recent_backups(monkeypatch):
    monkeypatch.setattr(bs, "hold_since", lambda: datetime.date(2027, 6, 1))
    removed = bs.plan_for("local", days(40))
    assert all(bs.stamp_date(s) < datetime.date(2027, 6, 1) for s in removed)


def test_the_plan_command_reads_stamps_and_prints_only_removals(monkeypatch):
    BackupSchedule.objects.update_or_create(
        pk=1, defaults={"local_daily": 7, "local_weekly": 4, "local_monthly": 3}
    )
    stamps = days(60)
    lines = "\n".join([f"{stamps[59]} kept", *stamps[:59], "not-a-stamp; rm -rf /"])
    monkeypatch.setattr("sys.stdin", io.StringIO(lines))
    out = io.StringIO()
    call_command("backup_prune_plan", "--where", "local", stdout=out)
    printed = out.getvalue().split()
    _keep, expected = bs.plan(stamps, bs.FLOOR, kept_marked=frozenset({stamps[59]}))
    assert printed == expected and stamps[59] not in printed  # the safety backup kept
    assert not set(printed) & set(stamps[:7])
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
    for local in ((0, 4, 12), (6, 4, 12), (7, 3, 12), (7, 4, 2)):  # under the floors
        with pytest.raises(bs.ScheduleError):
            bs.save(
                mode="daily",
                run_at=datetime.time(3, 0),
                local=local,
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
        local=(9, 5, 12),
        offsite=(10, 4, 24),
        actor=sysadmin,
    )
    assert (s.mode, s.local_weekly, s.offsite_monthly) == ("off", 5, 24)
    assert s.lowering is None  # nothing below the defaults
    event = AuditEvent.objects.get(action="system.backup_schedule_saved")
    assert event.metadata["local"] == "9/5/12" and event.metadata["run_at"] == "04:15"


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
            "local_weekly": 5,
            "local_monthly": 12,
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


def test_a_failed_backup_never_stands_in_for_todays(agent):
    """CodeRabbit sweep (core): only a backup that succeeded counts as one
    that just ran."""
    HostTask.objects.create(
        kind=HostTask.Kind.BACKUP, state="failed", finished_at=at(2, 20), requested_by=None
    )
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    assert bs.run_scheduled(at(2, 35)) == "backup"


def test_a_refused_request_leaves_today_to_try_again(agent):
    """CodeRabbit sweep (core): today is marked only with the task made,
    so a request refused because another task started is asked again."""
    BackupSchedule.objects.update_or_create(pk=1, defaults={"run_at": datetime.time(2, 30)})
    real = HostTask.objects.create

    def refused(**kw):
        raise RuntimeError("another task is active")

    agent.setattr(HostTask.objects, "create", refused)
    assert bs.run_scheduled(at(2, 35)) == ""
    assert BackupSchedule.get().last_scheduled_on is None
    agent.setattr(HostTask.objects, "create", real)
    assert bs.run_scheduled(at(2, 40)) == "backup"
    assert BackupSchedule.get().last_scheduled_on == datetime.date(2027, 7, 1)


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


# --- Lowering retention below the defaults (EXP-001) -----------------------------------------


def _fresh(user):
    import time
    from types import SimpleNamespace

    from core import fresh_mfa

    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
    )


def _lower(actor, request):
    return bs.save(
        mode="daily",
        run_at=datetime.time(2, 30),
        local=(7, 4, 3),
        offsite=(7, 4, 6),
        actor=actor,
        request=request,
    )


def _counts_now():
    s = BackupSchedule.get()
    return (s.local_daily, s.local_weekly, s.local_monthly, s.offsite_monthly)


def test_lowering_below_the_defaults_needs_a_fresh_check_and_a_board_member(
    sysadmin, django_capture_on_commit_callbacks
):
    from core import delayed

    board = make_member(board=True)
    make_member(board=True)  # two board members: not the sole board member (D177)
    with pytest.raises(bs.ScheduleError, match="fresh check"):
        _lower(sysadmin, None)
    with django_capture_on_commit_callbacks(execute=True):
        s = _lower(sysadmin, _fresh(sysadmin))
    assert s.lowering is not None and _counts_now() == (7, 4, 12, 12)  # nothing changed yet
    assert any("Keep fewer backups" in m.subject for m in mail.outbox)  # the board is told
    with pytest.raises(bs.ScheduleError, match="already waiting"):
        _lower(sysadmin, _fresh(sysadmin))
    with pytest.raises(PermissionDenied):
        delayed.agree(s.lowering, actor=sysadmin, request=_fresh(sysadmin))  # not the board
    with pytest.raises(delayed.DelayedError, match="fresh check"):
        delayed.agree(s.lowering, actor=board, request=None)
    delayed.agree(s.lowering, actor=board, request=_fresh(board))
    assert _counts_now() == (7, 4, 12, 12)  # the 48-hour notice runs
    assert delayed.apply_due() == 0
    later = timezone.now() + datetime.timedelta(hours=bs.LOWER_DELAY_HOURS, minutes=1)
    assert delayed.apply_due(now=later) == 1
    assert _counts_now() == (7, 4, 3, 6)


def test_a_board_member_may_cancel_a_lowering(sysadmin):
    from core import delayed

    s = _lower(sysadmin, _fresh(sysadmin))
    board = make_member(board=True)
    delayed.cancel(s.lowering, actor=board, note="Keep twelve months")
    later = timezone.now() + datetime.timedelta(days=5)
    assert delayed.apply_due(now=later) == 0
    assert _counts_now() == (7, 4, 12, 12)


def test_raising_or_keeping_the_defaults_takes_effect_at_once(sysadmin):
    s = bs.save(
        mode="daily",
        run_at=datetime.time(2, 30),
        local=(14, 8, 24),
        offsite=(7, 4, 12),
        actor=sysadmin,
    )
    assert s.lowering is None and _counts_now() == (14, 8, 24, 12)
    # Back down to the defaults: never below them, so no second person.
    s = bs.save(
        mode="daily",
        run_at=datetime.time(2, 30),
        local=(7, 4, 12),
        offsite=(7, 4, 12),
        actor=sysadmin,
    )
    assert s.lowering is None and _counts_now() == (7, 4, 12, 12)


def test_the_page_says_a_lowering_waits_for_the_board(client, sysadmin):
    from core import fresh_mfa

    client.force_login(sysadmin)
    session = client.session
    import time

    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    response = client.post(
        reverse("backup_schedule"),
        {
            "mode": "daily",
            "run_at": "02:30",
            "local_daily": 7,
            "local_weekly": 4,
            "local_monthly": 3,
            "offsite_daily": 7,
            "offsite_weekly": 4,
            "offsite_monthly": 12,
        },
        follow=True,
    )
    assert "needs a board member to agree" in response.content.decode()
    assert _counts_now() == (7, 4, 12, 12)
    below = client.post(
        reverse("backup_schedule"),
        {
            "mode": "daily",
            "run_at": "02:30",
            "local_daily": 1,
            "local_weekly": 0,
            "local_monthly": 0,
            "offsite_daily": 1,
            "offsite_weekly": 0,
            "offsite_monthly": 0,
        },
    )
    assert below.status_code in (200, 400) and _counts_now() == (7, 4, 12, 12)


# --- The host's own floors in prune-backups.sh (EXP-001, SEC-004) ---------------------------


def _host(tmp_path, stamps, plan, *, hold=False, offsite=True, docker_log=None):
    import shutil
    import subprocess  # nosec B404 - runs the repository's own script
    from pathlib import Path

    bash = shutil.which("bash")
    if bash is None or shutil.which("date") is None:
        pytest.skip("bash and date are needed")
    poc = tmp_path / "app" / "infra" / "poc"
    poc.mkdir(parents=True)
    shutil.copy(Path("infra/poc/prune-backups.sh"), poc / "prune-backups.sh")
    (tmp_path / "app" / ".env").write_text("BACKUP_S3_BUCKET=\n")
    root = tmp_path / "backups"
    for s in stamps:
        d = root / s
        d.mkdir(parents=True)
        for f in ("db.dump.enc", "files.tar.enc", "HMAC-SHA256"):
            (d / f).write_bytes(b"x")
    if hold:
        (root / "HOLD").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("id", "echo 0\n"),
        # A compromised web container: names whatever PLAN says.
        (
            "docker",
            'echo "$*" >>"$DOCKER_LOG"; case "$*" in '
            '*backup_prune_plan*) cat >/dev/null; printf "%s" "$PLAN";; '
            '*offsite_configured*) exit "$NO_OFFSITE";; esac\n',
        ),
    ):
        (bin_dir / name).write_text("#!/usr/bin/env bash\n" + body)
        (bin_dir / name).chmod(0o755)
    result = subprocess.run(  # noqa: S603  # nosec B603
        [bash, str(poc / "prune-backups.sh")],
        capture_output=True,
        text=True,
        env=child_env(
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOA_BACKUP_DIR": str(root),
                "PLAN": "\n".join(plan) + "\n",
                "DOCKER_LOG": str(docker_log or tmp_path / "docker.log"),
                "NO_OFFSITE": "0" if offsite else "1",
            }
        ),
        timeout=3 * 3600,
    )
    assert result.returncode == 0, result.stderr
    left = sorted(p.name for p in root.iterdir() if p.is_dir())
    return result.stdout, left


def test_the_host_keeps_its_floors_whatever_the_portal_lists(tmp_path):
    stamps = days(120)
    out, left = _host(tmp_path, stamps, stamps)  # the portal names every backup
    floor_keep, _remove = bs.plan(stamps, bs.FLOOR)
    assert floor_keep <= set(left)  # the host's floors match the portal's
    assert len(stamps) - len(left) == 31  # at most 31 removed in one run
    assert "inside the server's own floors" in out


def test_the_host_removes_what_the_portal_plans_within_the_floors(tmp_path):
    stamps = days(40)
    keep, remove = bs.plan(stamps, bs.FLOOR)
    _out, left = _host(tmp_path, stamps, remove)
    assert set(left) == keep


def test_a_host_hold_file_stops_every_removal(tmp_path):
    stamps = days(40)
    out, left = _host(tmp_path, stamps, stamps, hold=True)
    assert left == sorted(stamps) and "HOLD file" in out
