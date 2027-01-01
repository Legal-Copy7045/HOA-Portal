"""D137 part B: the quarterly disaster recovery test. The schedule (community
time), the on-demand start (sysadmin, fresh second factor), the refusals,
the append-only record, the notices (a failure urgent, past the digest),
the checks run inside the throwaway copy, the backup's manifest and its
keyed checksum, and the server script's teardown whatever happens."""

from __future__ import annotations

import datetime
import importlib.util
import json
import logging
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own script with fakes
import sys
import time
from io import StringIO
from pathlib import Path

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, credentials, dr_test, health, host_tasks
from core.append_only import AppendOnlyError
from core.credential_checks import TestResult as Result
from core.models import DrTest, HostTask
from core.tests.ops_pages import ops_page
from core.tests.script_env import script_env

pytestmark = pytest.mark.django_db

Kind = HostTask.Kind
POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
READ_ID = "TESTONLY" + "readkeyid01"
READ_SECRET = "TESTONLY" + "-read-secret-" + "0" * 20  # nosec B105 - fictional
TZ = timezone.get_default_timezone()


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _fresh(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


@pytest.fixture
def board_member():
    return _with_mfa(make_member(board=True, lots=[LotFactory()]))


@pytest.fixture
def offsite(admin, monkeypatch):
    """Off-site backups and the read-only key saved (fake tests)."""
    monkeypatch.setattr(
        credential_checks,
        "TESTERS",
        {k: (lambda: Result(True, "ok", "Fake.")) for k in credential_checks.TESTERS},
    )
    credentials.save(
        admin,
        "offsite_backup",
        {
            "BACKUP_S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
            "BACKUP_S3_BUCKET": "oak-creek-backups",
            "BACKUP_S3_ACCESS_KEY_ID": "TESTONLY" + "writekeyid1",
            "BACKUP_S3_SECRET_ACCESS_KEY": "TESTONLY" + "-write-" + "0" * 20,
        },
        test=Result(True, "ok", "Fake."),
    )
    credentials.save(
        admin,
        "offsite_readonly",
        {"BACKUP_S3_READ_ACCESS_KEY_ID": READ_ID, "BACKUP_S3_READ_SECRET_ACCESS_KEY": READ_SECRET},
        test=Result(True, "ok", "Fake."),
    )
    credentials.forget()
    mail.outbox.clear()


def _local(*args):
    return datetime.datetime(*args, tzinfo=TZ)


# --- The schedule -------------------------------------------------------------------------


def test_the_slot_is_the_first_sunday_of_the_quarter_in_community_time():
    assert dr_test.quarter_slot(_local(2027, 1, 15, 12)) == _local(2027, 1, 3, 5)
    assert dr_test.quarter_slot(_local(2027, 6, 30, 23)) == _local(2027, 4, 4, 5)
    assert dr_test.quarter_slot(_local(2026, 11, 29, 9)) == _local(2026, 10, 4, 5)
    assert dr_test.next_slot(_local(2026, 11, 29, 9)) == _local(2027, 1, 3, 5)
    assert dr_test.next_slot(_local(2027, 1, 3, 4)) == _local(2027, 1, 3, 5)
    assert str(TZ)  # community time is the portal's TIME_ZONE


def test_the_rule_is_on_by_default_and_has_its_guide():
    from community import pa_law
    from community.rules import REGISTRY, rule

    assert rule(dr_test.RULE) is True and REGISTRY[dr_test.RULE].group == "Server warnings"
    assert dr_test.RULE in pa_law.GUIDES


def test_scheduled_test_is_requested_once_when_due(offsite):
    assert dr_test.schedule_due(_local(2027, 1, 2, 12)) is None  # before the slot
    assert dr_test.schedule_due(_local(2027, 1, 3, 3)) is None  # before 05:00 that day
    task = dr_test.schedule_due(_local(2027, 1, 3, 5, 11))
    assert isinstance(task, HostTask) and task.kind == Kind.DR_TEST
    assert task.requested_by_id is None and task.state == HostTask.State.REQUESTED
    event = AuditEvent.objects.filter(action="system.task_requested").latest("id")
    assert event.metadata["kind"] == "dr_test" and event.actor_id is None
    HostTask.objects.filter(pk=task.pk).update(state="failed", finished_at=timezone.now())
    # Not again within RETRY_HOURS, and never twice a quarter once one ran.
    assert dr_test.schedule_due(_local(2027, 1, 3, 9)) is None
    dr_test.record(HostTask.objects.get(pk=task.pk), {"outcome": "failed", "reason": "x"})
    # Recorded today, which in a quarter's first days is before its slot: seen from two weeks ago.
    assert dr_test.done_this_quarter(timezone.now() - datetime.timedelta(days=14))


def test_no_scheduled_test_when_switched_off(offsite, monkeypatch):
    monkeypatch.setattr(dr_test, "enabled", lambda: False)
    assert dr_test.schedule_due(_local(2027, 1, 3, 6)) is None
    assert not HostTask.objects.filter(kind=Kind.DR_TEST).exists()


def test_never_while_a_backup_or_restore_is_running(offsite, admin):
    HostTask.objects.create(kind=Kind.BACKUP, requested_by=admin)
    assert dr_test.schedule_due(_local(2027, 1, 3, 6)) is None
    assert not HostTask.objects.filter(kind=Kind.DR_TEST).exists()
    assert not DrTest.objects.exists()  # simply the next hour


def test_without_the_read_only_key_the_board_is_told_urgently(
    admin, board_member, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        dr = dr_test.schedule_due(_local(2027, 1, 3, 6))
    assert isinstance(dr, DrTest) and dr.outcome == DrTest.Outcome.REFUSED
    assert "Off-site backups are not set up" in dr.reason
    subjects = {m.subject for m in mail.outbox}
    assert any("URGENT" in s and "could not start" in s for s in subjects)
    to = {a for m in mail.outbox for a in m.to}
    assert board_member.email in to and admin.email in to
    # Once, then again only after RETRY_HOURS.
    assert dr_test.schedule_due(_local(2027, 1, 3, 7)) is None


# --- On demand -------------------------------------------------------------------------


def test_a_sysadmin_starts_one_with_the_word_and_no_fresh_check(rf, admin, offsite):
    with pytest.raises(host_tasks.HostTaskRefused, match="Type TEST"):
        dr_test.request_now(admin, request=_fresh(rf, admin), confirmation="test")
    task = dr_test.request_now(admin, request=None, confirmation="TEST")  # D168
    assert task.kind == Kind.DR_TEST and task.state == HostTask.State.REQUESTED
    assert task.requested_by_id == admin.pk
    # The plain Start button refuses it: its own page only.
    with pytest.raises(host_tasks.HostTaskRefused, match="own page"):
        host_tasks.request_task(admin, Kind.DR_TEST)


def test_refused_without_the_read_only_key_or_while_busy(rf, admin):
    with pytest.raises(host_tasks.HostTaskRefused, match="Off-site backups are not set up"):
        dr_test.request_now(admin, request=_fresh(rf, admin), confirmation="TEST")


def test_refused_while_a_backup_runs(rf, admin, offsite):
    HostTask.objects.create(kind=Kind.BACKUP, requested_by=admin, state="running")
    with pytest.raises(host_tasks.HostTaskRefused, match="never runs alongside"):
        dr_test.request_now(admin, request=_fresh(rf, admin), confirmation="TEST")


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "board"])
def test_only_sysadmins_reach_the_page_or_start_one(client, rf, who, offsite):
    roles = {"manager": [Role.MANAGER], "auditor": [Role.AUDITOR]}.get(who, [])
    user = _with_mfa(
        make_member(
            roles=roles, board=who == "board", lots=[LotFactory()] if who == "owner" else []
        )
    )
    _mfa(client, user)
    assert client.get(reverse("dr_test")).status_code == 403
    assert client.post(reverse("dr_test"), {"confirm": "TEST"}).status_code == 403
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        dr_test.request_now(user, request=_fresh(rf, user), confirmation="TEST")
    assert not HostTask.objects.filter(kind=Kind.DR_TEST).exists()


def test_the_page_needs_no_fresh_second_factor_and_starts_one(client, admin, offsite):
    client.force_login(admin)  # D168: no fresh check
    page = client.get(reverse("dr_test")).content.decode()
    assert "Once a quarter: the first Sunday of January, April, July and October" in page
    assert client.post(reverse("dr_test"), {"confirm": "TEST"}).status_code == 302
    assert HostTask.objects.filter(kind=Kind.DR_TEST, requested_by=admin).exists()


# --- The record --------------------------------------------------------------------------

ALL_OK = {name: {"ok": True, "detail": "fine"} for name in dr_test.CHECKS}


def _task(admin=None, state="running"):
    return HostTask.objects.create(
        kind=Kind.DR_TEST,
        requested_by=admin,
        requested_by_user_id=getattr(admin, "pk", None),
        state=state,
        started_at=timezone.now(),
    )


def test_a_pass_is_recorded_append_only_and_audited(admin):
    task = _task(admin)
    dr = dr_test.record(
        task,
        {
            "outcome": "passed",
            "stamp": "2026-11-29T0230Z",
            "restore_seconds": 840,
            "checks": {**ALL_OK, "made_up": {"ok": False, "detail": "x"}},
            "torn_down": True,
        },
    )
    assert dr.outcome == "passed" and dr.trigger == "on_demand" and dr.within_target
    assert "made_up" not in dr.checks
    assert dr_test.record(task, {"outcome": "failed"}) == dr  # once per task
    with pytest.raises(AppendOnlyError):
        dr.reason = "changed"
        dr.save()
    with pytest.raises(AppendOnlyError):
        DrTest.objects.filter(pk=dr.pk).delete()
    event = AuditEvent.objects.get(action="system.dr_test_recorded")
    assert event.metadata == {
        "outcome": "passed",
        "trigger": "on_demand",
        "restore_seconds": 840,
        "within_target": True,
        "failed_step": "",
        "torn_down": True,
    }


def test_a_pass_with_a_failed_check_is_a_failure_and_words_are_cleaned():
    dr = dr_test.record(
        _task(),
        {
            "outcome": "passed",
            "checks": {**ALL_OK, "row_counts": {"ok": False, "detail": "1 of 9 differ"}},
            "reason": "owner jane@example.org key " + "A" * 40 + " in /var/lib/x/y",
            "stamp": "not a stamp; rm",
            "restore_seconds": "lots",
        },
    )
    assert dr.outcome == "failed" and dr.failed_step == "row_counts"
    assert dr.trigger == "scheduled" and dr.backup_stamp == "" and dr.restore_seconds is None
    assert "@" not in dr.reason and "A" * 40 not in dr.reason and "/var/lib" not in dr.reason


def test_a_pass_that_leaves_out_a_check_is_a_failure():
    """CodeRabbit sweep (core): a pass names every check, not only some."""
    dr = dr_test.record(
        _task(), {"outcome": "passed", "checks": {"preflight": {"ok": True, "detail": "ok"}}}
    )
    assert dr.outcome == "failed"


def test_record_dr_test_command_reads_the_agents_json(admin, monkeypatch):
    task = _task(admin)
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"outcome": "passed", "checks": ALL_OK})))
    out = StringIO()
    call_command("record_dr_test", "--task", str(task.pk), stdout=out)
    assert DrTest.objects.get(task=task).outcome == "passed" and "passed" in out.getvalue()


def test_a_cut_off_test_is_recorded_failed_and_told_urgently_past_the_digest(
    admin, board_member, django_capture_on_commit_callbacks
):
    from core.scoping import system_access

    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=board_member.person, defaults={"weekly_digest": True}
        )
    task = _task(admin)
    HostTask.objects.filter(pk=task.pk).update(
        state="failed",
        finished_at=timezone.now(),
        summary="Stopped: it took longer than 28 minutes.",
    )
    with django_capture_on_commit_callbacks(execute=True):
        host_tasks.record_finished()
    dr = DrTest.objects.get(task=task)
    assert dr.outcome == "failed" and dr.torn_down is None and "28 minutes" in dr.reason
    urgent = [m for m in mail.outbox if "URGENT" in m.subject]
    to = {a for m in urgent for a in m.to}
    assert board_member.email in to and admin.email in to  # not held for the digest


def test_a_pass_is_a_routine_update_for_the_board_and_sysadmins(
    admin, board_member, django_capture_on_commit_callbacks
):
    task = _task(admin)
    dr_test.record(
        task, {"outcome": "passed", "checks": ALL_OK, "restore_seconds": 600, "torn_down": True}
    )
    HostTask.objects.filter(pk=task.pk).update(state="succeeded", finished_at=timezone.now())
    with django_capture_on_commit_callbacks(execute=True):
        host_tasks.record_finished()
    sent = [m for m in mail.outbox if "Disaster recovery test passed" in m.subject]
    to = {a for m in sent for a in m.to}
    assert board_member.email in to and admin.email in to
    assert all("URGENT" not in m.subject for m in sent)
    assert "10 min 00 s" in sent[0].body


# --- What people see -------------------------------------------------------------------


def test_server_tasks_and_system_status_show_the_last_test(client, admin, offsite):
    dr_test.record(
        _task(admin),
        {"outcome": "passed", "checks": ALL_OK, "restore_seconds": 905, "torn_down": True},
    )
    _mfa(client, admin)
    tasks = ops_page(client, "server_tasks").content.decode()
    assert 'data-testid="dr-test-line"' in tasks and "15 min 05 s" in tasks
    status = ops_page(client, "system_status").content.decode()
    assert 'data-testid="dr-test-card"' in status and "Disaster recovery test" in status


def test_the_health_check(offsite, settings, admin):
    settings.DEPLOYMENT_STAGE = "production"
    ok, detail = dr_test.health()
    assert ok and "Not production-ready" in detail
    dr_test.record(_task(admin), {"outcome": "failed", "reason": "Row counts differ."})
    ok, detail = dr_test.health()
    assert not ok and "Row counts differ" in detail
    assert "dr_test" in {key for key, _l, _f in health.CHECKS}


def test_the_health_check_is_not_applicable_without_offsite_backups(settings):
    settings.BACKUP_S3_BUCKET = ""
    credentials.forget()
    assert dr_test.health() is None


def test_the_setup_wizard_shows_the_test_and_its_schedule(client, board_member):
    client.force_login(board_member)
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    assert 'data-testid="setup-dr-test"' in page and "first Sunday of January" in page
    monitoring = client.get(reverse("setup_step", args=["monitoring"])).content.decode()
    assert "Run the disaster recovery test once a quarter" in monitoring


# --- The checks inside the throwaway copy ----------------------------------------------


def test_manifest_and_row_counts():
    tables = dr_test.key_tables()
    assert "audit_auditevent" in tables and "core_drtest" in tables
    counts = dr_test.manifest_counts()
    manifest = dr_test.merge_manifest(counts, counts)
    assert dr_test.check_row_counts(manifest)["ok"]
    table = next(iter(manifest["tables"]))
    _lo, hi = manifest["tables"][table]
    bad = {**manifest, "tables": {**manifest["tables"], table: [hi + 1, hi + 2]}}
    result = dr_test.check_row_counts(bad)
    assert not result["ok"] and table in result["detail"]
    assert not dr_test.check_row_counts({})["ok"]
    assert not dr_test.check_row_counts({**manifest, "tables": {"x; drop": [0, 0]}})["ok"]


def test_manifest_brackets_rows_added_during_the_dump():
    merged = dr_test.merge_manifest({"a": 3, "b": 5}, {"a": 4, "b": 5, "c": 1})
    assert merged["tables"] == {"a": [3, 4], "b": [5, 5], "c": [1, 1]}


def test_migrations_and_append_only_checks_pass_on_a_good_copy():
    assert dr_test.check_migrations()["ok"]
    result = dr_test.check_append_only()
    assert result["ok"] and "tables protected" in result["detail"]


def test_file_sample_is_hash_checked(monkeypatch):
    import hashlib

    good, changed = b"fictional file one", b"fictional file two"
    rows = [(1, "a", hashlib.sha256(good).hexdigest())]

    class Manager:
        def exclude(self, **kw):
            return self

        def values_list(self, *names):
            return rows

    class Model:
        _base_manager = Manager()

    files = {"a": good}
    monkeypatch.setattr(dr_test, "_file_models", lambda: [Model])
    from django.core.files.storage import default_storage

    monkeypatch.setattr(default_storage, "open", lambda name, mode="rb": StringIOBytes(files[name]))
    assert dr_test.check_files()["ok"]
    files["a"] = changed
    result = dr_test.check_files()
    assert not result["ok"] and "1 of 1" in result["detail"]
    files.clear()
    assert not dr_test.check_files()["ok"]  # missing


class StringIOBytes:
    def __init__(self, data):
        import io

        self._b = io.BytesIO(data)

    def __enter__(self):
        return self._b

    def __exit__(self, *exc):
        return False


def test_backup_manifest_and_dr_verify_commands(monkeypatch):
    out = StringIO()
    call_command("backup_manifest", stdout=out)
    before = out.getvalue()
    monkeypatch.setattr("sys.stdin", StringIO(before))
    out = StringIO()
    call_command("backup_manifest", "--merge", stdout=out)
    manifest = json.loads(out.getvalue())
    assert manifest["format"] == dr_test.MANIFEST_FORMAT
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps(manifest)))
    out = StringIO()
    call_command("dr_verify", stdout=out)
    checks = json.loads(out.getvalue())
    assert set(checks) == {"migrations", "row_counts", "files", "append_only"}
    assert all(c["ok"] for c in checks.values())
    monkeypatch.setattr("sys.stdin", StringIO("{}"))
    with pytest.raises(SystemExit):
        call_command("dr_verify", stdout=StringIO())


def test_no_secret_or_personal_data_in_logs_or_audit(admin, offsite, caplog, rf):
    caplog.set_level(logging.DEBUG)
    dr_test.request_now(admin, request=_fresh(rf, admin), confirmation="TEST")
    task = HostTask.objects.get(kind=Kind.DR_TEST)
    dr_test.record(task, {"outcome": "failed", "reason": f"{admin.email} {READ_SECRET}"})
    audit = json.dumps(list(AuditEvent.objects.values_list("metadata", flat=True)))
    dr = DrTest.objects.get()
    for text in (caplog.text, audit, dr.reason, json.dumps(dr.checks)):
        assert READ_SECRET not in text and admin.email not in text


# --- The backup's keyed checksum covers the manifest -----------------------------------


def _mac():
    spec = importlib.util.spec_from_file_location("backup_mac", POC / "backup_mac.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["backup_mac"] = module
    spec.loader.exec_module(module)
    return module


def test_the_manifest_is_signed_and_checked(tmp_path):
    mac = _mac()
    stamp = "2026-11-29T0230Z"
    d = tmp_path / stamp
    d.mkdir()
    for name in mac.FILES:
        (d / name).write_bytes(b"fictional " + name.encode())
    key = b"TESTONLY" + b"backupkey" * 4
    mac.sign(d, key, stamp)
    assert mac.verify(d, key) == stamp  # an older backup: no manifest
    (d / "MANIFEST.json").write_text('{"format": "x"}')
    with pytest.raises(mac.Refused, match=r"MANIFEST\.json has no keyed checksum"):
        mac.verify(d, key)
    mac.sign(d, key, stamp)
    assert mac.verify(d, key) == stamp
    (d / "MANIFEST.json").write_text('{"format": "y"}')
    with pytest.raises(mac.Refused, match="fails its keyed checksum"):
        mac.verify(d, key)
    (d / "MANIFEST.json").unlink()
    with pytest.raises(mac.Refused, match="missing"):
        mac.verify(d, key)


def test_backup_sh_writes_and_copies_the_manifest():
    text = (POC / "backup.sh").read_text()
    assert text.index("backup_manifest 2>") < text.index("pg_dump")
    assert text.index("pg_dump") < text.index("backup_manifest --merge")
    assert text.index("MANIFEST.json") < text.index('backup_mac.py" sign')
    assert (
        "KEEP APP_VERSION MANIFEST.json db.dump.enc files.tar.enc SHA256SUMS HMAC-SHA256;" in text
    )


# --- The server script: refusals and teardown whatever happens ------------------------

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
args=" $* "
case "$args" in
  *" record_dr_test "*) cat > "$FAKE_DIR/result.json" ;;
  *" pull_backup --read-only --list "*)
    [ -n "${FAKE_NO_LIST:-}" ] && exit 1; echo 2026-11-29T0230Z ;;
  *" pull_backup --read-only --size "*) echo "${FAKE_SIZE-1024}" ;;
  *" pull_backup --read-only --name "*) echo "fictional encrypted bytes" ;;
  *" info "*) echo "$FAKE_DIR" ;;
  *" ps -aq "*|*" volume ls "*) [ -n "${FAKE_LEFT:-}" ] && echo leftover ;;
esac
exit 0
"""


@pytest.fixture
def vm(tmp_path):
    app = tmp_path / "app"
    (app / "infra" / "poc").mkdir(parents=True)
    for name in ("dr-test.sh", "lib.sh", "backup_mac.py"):
        shutil.copy(POC / name, app / "infra" / "poc" / name)
    (app / ".env").write_text("HOA_DB_NAME=hoa\nHOA_OWNER_DB_USER=owner\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fakes = {
        "docker": FAKE_DOCKER,
        "id": "#!/usr/bin/env bash\necho 0\n",
        "systemctl": '#!/usr/bin/env bash\n[ -n "${FAKE_BACKUP:-}" ] && exit 0; exit 3\n',
        "pgrep": "#!/usr/bin/env bash\nexit 1\n",
        "flock": '#!/usr/bin/env bash\n[ -z "${FAKE_LOCKED:-}" ]\n',
        "df": '#!/usr/bin/env bash\necho "Filesystem 1K-blocks Used Available Use% Mounted"\n'
        'echo "fake 100 1 ${FAKE_FREE_KB:-99999999} 1% /"\n',
    }
    for name, body in fakes.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    key = tmp_path / "backup.key"
    key.write_text("TESTONLY" + "backupkey" * 4 + "\n")
    return app, bin_dir, tmp_path, key


def _run_dr(vm, **env):
    app, bin_dir, tmp, key = vm
    work = tmp / "work"
    work.mkdir(exist_ok=True)
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(app / "infra" / "poc" / "dr-test.sh"), "41"],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        env=script_env(
            {
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "FAKE_LOG": str(tmp / "docker.log"),
                "FAKE_DIR": str(tmp),
                "HOA_TASK_WORK": str(work),
                "HOA_BACKUP_KEY": str(key),
                "HOA_DR_LOCK": str(tmp / "dr.lock"),
                "HOA_DR_DOWNLOAD_ROOT": str(tmp),
                **env,
            }
        ),
    )
    log = (tmp / "docker.log").read_text() if (tmp / "docker.log").exists() else ""
    res = tmp / "result.json"
    return result, log, json.loads(res.read_text()) if res.exists() else None


@needs_bash
def test_script_refuses_while_a_backup_runs_and_still_tears_down(vm):
    result, log, out = _run_dr(vm, FAKE_BACKUP="1")
    assert result.returncode != 0 and "A backup is running" in result.stderr
    assert out["outcome"] == "refused" and out["failed_step"] == "preflight"
    assert out["torn_down"] is True and "down -v" in log
    assert "pull_backup" not in log  # nothing fetched


@needs_bash
def test_a_second_test_never_removes_the_copy_of_the_one_running(vm):
    """CodeRabbit sweep: the lock belongs to the other test, and so does the copy."""
    result, log, out = _run_dr(vm, FAKE_LOCKED="1")
    assert result.returncode != 0 and "Another disaster recovery test" in result.stderr
    assert out["outcome"] == "refused" and "down -v" not in log


@needs_bash
@pytest.mark.parametrize("size", ["", "0", "unknown", "12 34x"])
def test_a_backup_of_unknown_size_is_not_downloaded(vm, size):
    _result, log, out = _run_dr(vm, FAKE_SIZE=size)
    assert out["outcome"] == "refused" and out["failed_step"] == "disk_space"
    assert "--name" not in log and out["torn_down"] is True


@needs_bash
def test_script_refuses_without_room_on_disk(vm):
    _result, log, out = _run_dr(vm, FAKE_FREE_KB="1000")
    assert out["outcome"] == "refused" and out["failed_step"] == "disk_space"
    assert "Not enough free disk for the test" in out["reason"]
    assert "--name" not in log and out["torn_down"] is True


@needs_bash
def test_script_refuses_without_the_read_only_key(vm):
    _result, _log, out = _run_dr(vm, FAKE_NO_LIST="1")
    assert out["outcome"] == "refused" and "read-only key" in out["reason"]


@needs_bash
def test_script_tears_down_after_a_failure_and_records_it(vm):
    """A download whose keyed checksum fails: nothing is restored, the copy
    and the download are removed, the result recorded with the live portal."""
    _app, _bin_dir, tmp, _key = vm
    result, log, out = _run_dr(vm)
    assert out["outcome"] == "failed" and out["failed_step"] == "signature"
    assert out["checks"]["download"]["ok"] and not out["checks"]["signature"]["ok"]
    assert out["checks"]["teardown"]["ok"] and out["torn_down"] is True
    assert "--project-name hoa-dr-test" in log and "down -v" in log
    assert "pg_restore" not in log
    assert "--read-only --name 2026-11-29T0230Z-db.dump.enc" in log
    assert not list(tmp.glob("hoa-dr-test.*"))  # the download is gone
    assert "restore_seconds" not in out
    # Never the live project's volumes, never the write key's listing.
    assert "pull_backup --list" not in log.replace("--read-only --list", "")
    assert READ_SECRET not in result.stdout + result.stderr


@needs_bash
def test_a_copy_that_will_not_go_is_reported(vm):
    _result, _log, out = _run_dr(vm, FAKE_LEFT="1", FAKE_BACKUP="1")
    assert out["torn_down"] is False and not out["checks"]["teardown"]["ok"]


def test_the_agent_maps_dr_test_and_tears_down_after_a_failure():
    text = (POC / "host-tasks.sh").read_text()
    assert 'TASK_CMD=(bash "$APP_DIR/infra/poc/dr-test.sh")' in text
    assert "TASK_TEARDOWN=1" in text and 'dr-test.sh" --teardown' in text
    conf = (POC / "egress-firewall.conf").read_text()
    assert "hoa-dr-test" in conf.split("EXTRA_PROJECTS=", 1)[1].splitlines()[0]
    script = (POC / "dr-test.sh").read_text()
    # The copy never gets the live keys: no key-encryption key, no off-site keys.
    assert 'export FILE_STORE_FORCE_LOCAL=true CREDENTIALS_KEK=""' in script
    assert 'BACKUP_S3_READ_SECRET_ACCESS_KEY=""' in script
    assert "trap finish EXIT" in script


# --- Owner's DR test, 2026-12-03: the file import's own audit event -------------------


def test_row_counts_name_the_numbers_but_never_a_row():
    manifest = dr_test.merge_manifest(dr_test.manifest_counts(), dr_test.manifest_counts())
    lo, hi = manifest["tables"]["audit_auditevent"]
    bad = {**manifest, "tables": {**manifest["tables"], "audit_auditevent": [lo + 5, hi + 5]}}
    detail = dr_test.check_row_counts(bad)["detail"]
    assert "audit_auditevent" in detail
    assert f"{lo} in the copy" in detail and f"{lo + 5}" in detail


def test_the_file_imports_own_audit_event_would_push_the_audit_count_past_the_backup(admin):
    """Why dr-test.sh counts rows before importing files: the import is audited
    (SEC-009), so a count taken after it is one audit row over the manifest."""
    from audit.models import Channel
    from audit.services import record_event

    counts = dr_test.manifest_counts()
    manifest = dr_test.merge_manifest(counts, counts)
    assert dr_test.check_row_counts(manifest)["ok"]
    record_event("backup.files_imported", actor=None, channel=Channel.CLI, metadata={"count": 6})
    result = dr_test.check_row_counts(manifest)
    assert not result["ok"] and "audit_auditevent" in result["detail"]


def test_dr_verify_runs_only_or_skips_named_checks(monkeypatch):
    counts = dr_test.manifest_counts()
    manifest = json.dumps(dr_test.merge_manifest(counts, counts))
    monkeypatch.setattr("sys.stdin", StringIO(manifest))
    out = StringIO()
    call_command("dr_verify", "--only", "row_counts", stdout=out)
    assert set(json.loads(out.getvalue())) == {"row_counts"}
    monkeypatch.setattr("sys.stdin", StringIO(manifest))
    out = StringIO()
    call_command("dr_verify", "--skip", "row_counts", stdout=out)
    assert set(json.loads(out.getvalue())) == {"migrations", "files", "append_only"}
    monkeypatch.setattr("sys.stdin", StringIO(manifest))
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("dr_verify", "--only", "row_counts;drop", stdout=out)


def test_the_script_counts_rows_before_the_file_import_and_reports_both():
    script = (POC / "dr-test.sh").read_text()
    early = script.index("dr_verify --only row_counts")
    assert script.index('check migrations 1 "applied, none left"') < early
    assert early < script.index("import_files --in -")
    assert "dr_verify --skip row_counts" in script
    assert '"$VERIFY" "$IMPORTED" "${COUNTS:-}"' in script
