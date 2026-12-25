"""System status -> Send a test alert (D136, item 13): sysadmins, at most
once every 10 minutes, the real host alert path end to end with a fixed text,
masked addresses in the result, the timeline and audit with counts only."""

from __future__ import annotations

import datetime
import io
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import sys
from pathlib import Path

import pytest
from django.core import mail
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import host_tasks
from core.child_env import child_env
from core.management.commands.host_alert import mask
from core.models import HostTask, OpsEvent, UpdateStatus
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db
POC = Path("infra/poc")
BASH = shutil.which("bash")


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN], email="jo.sysadmin@example.com")


def test_mask():
    assert mask("jo.sysadmin@example.com") == "j***@example.com"
    assert mask("nobody") == "***"


def test_the_test_kind_sends_and_reports_masked_addresses(admin, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("Test alert text."))
    call_command("host_alert", kind="test")
    out = capsys.readouterr().out
    assert "Test alert: j***@example.com sent" in out and "jo.sysadmin" not in out
    assert len(mail.outbox) == 1 and "Test alert" in mail.outbox[0].subject
    event = AuditEvent.objects.get(action="system.host_alert")
    assert event.metadata == {"kind": "test", "lines": 1, "sent": 1}
    assert OpsEvent.objects.filter(key="test", state="info").exists()


def test_a_failed_send_says_so(admin, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("Test alert text."))

    def boom(*a, **k):
        raise OSError("relay down")

    monkeypatch.setattr("core.management.commands.host_alert.send_mail", boom)
    with pytest.raises(CommandError, match=r"j\*\*\*@example.com failed"):
        call_command("host_alert", kind="test")


def test_sysadmins_ask_for_it_at_most_every_10_minutes(client, admin):
    client.force_login(admin)
    response = client.post(reverse("server_tasks"), {"kind": "test_alert", "next": "system_status"})
    assert response["Location"] == reverse("system_status")
    assert HostTask.objects.get().kind == "test_alert"
    HostTask.objects.update(state="succeeded", summary="Test alert: j***@example.com sent")
    with pytest.raises(host_tasks.HostTaskRefused, match="10 minutes"):
        host_tasks.request_task(admin, "test_alert")
    HostTask.objects.update(requested_at=timezone.now() - datetime.timedelta(minutes=11))
    host_tasks.request_task(admin, "test_alert")


def test_others_may_not(client):
    client.force_login(make_member(board=True))
    assert client.post(reverse("server_tasks"), {"kind": "test_alert"}).status_code == 403


def test_system_status_shows_the_result_or_a_silent_agent(client, admin):
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "host_security": {"falco": "active", "auditd": "active"},
            "agent_seen_at": timezone.now() - datetime.timedelta(hours=1),
        },
    )
    client.force_login(admin)
    host_tasks.request_task(admin, "test_alert")
    page = ops_page(client, "system_status").content.decode()
    assert "Send a test alert" in page and "agent is not answering" in page
    HostTask.objects.update(state="succeeded", summary="Test alert: j***@example.com sent")
    page = ops_page(client, "system_status").content.decode()
    assert "j***@example.com sent" in page


@pytest.mark.skipif(BASH is None, reason="bash not installed")
def test_the_agent_runs_the_fixed_alert_path(tmp_path):
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    log = tmp_path / "ran.log"
    (poc / "test-alert.sh").write_text(
        f'#!/usr/bin/env bash\necho "test-alert.sh $*" >> "{log}"\n'
        'echo "Test alert: j***@example.com sent"\n'
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bin_dir / "docker").chmod(0o755)
    harness = r"""
set -euo pipefail
APP_DIR="$1"; COMPOSE=(docker compose); HOST_TASK_LOG="$APP_DIR/tasks.log"
source "$2"
psql_run() { local sql; sql="$(cat)"
  { printf 'ARGS:'; printf ' [%s]' "$@"; printf '\n'; } >>"$APP_DIR/psql.log"
  case "$sql" in *"RETURNING id, kind"*) printf '31|test_alert\n' ;; esac; }
process_host_task
"""
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", harness, "a", str(tmp_path), str(POC / "host-tasks.sh")],
        capture_output=True,
        text=True,
        env=child_env(
            {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOA_TASK_WORK_ROOT": str(tmp_path / "w")}
        ),
        timeout=3 * 3600,
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text() == "test-alert.sh \n"
    psql = (tmp_path / "psql.log").read_text()
    assert "[summary=Test alert: j***@example.com sent]" in psql
    script = (POC / "test-alert.sh").read_text()
    assert "manage.py host_alert --kind test" in script
