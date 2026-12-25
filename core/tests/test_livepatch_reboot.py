"""Ubuntu Pro / Livepatch with the token on Keys and connections, and
restart awareness with "Restart the server" (D136, items 11 and 12): the
portal side, and the agent's side with fakes."""

from __future__ import annotations

import datetime
import importlib.util
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import sys
import time
from pathlib import Path
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import browser_ops, credential_checks, credentials, health, host_tasks
from core.child_env import child_env
from core.models import HostTask, HostTaskDecision, UpdateStatus
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "server.guarded_task")


POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
PRO_TOKEN = "TESTONLYprotoken0000000000"  # nosec B105 - fictional
CHECK = {"check": "keys-confirmed"}


HOSTILE_TOKEN = "abc; rm -rf /"  # nosec B105 - hostile input, not a secret


def _ss():
    spec = importlib.util.spec_from_file_location("server_secrets", POC / "server_secrets.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["server_secrets"] = module
    spec.loader.exec_module(module)
    return module


ss = _ss()


def _with_mfa(user):
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    return user


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


@pytest.fixture
def admin():
    return _with_mfa(make_member(roles=[Role.SYSADMIN], board=True))


@pytest.fixture
def agent_key(tmp_path, settings):
    key_file = tmp_path / "agent-key.pem"
    pem = ss.keygen(str(key_file))
    # The same key as the agent writes it on the host for the worker (EXP-001).
    (tmp_path / "agent-key.pub").write_text(pem)
    settings.AGENT_PUBLIC_KEY_FILE = str(tmp_path / "agent-key.pub")
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"agent_public_key": pem, "agent_seen_at": timezone.now()}
    )
    return key_file


def _states(**states):
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"host_security": states, "agent_seen_at": timezone.now()}
    )


# --- Livepatch ------------------------------------------------------------------------


def test_the_token_shape_is_checked():
    problems = credential_checks.validate(
        "livepatch", {"UBUNTU_PRO_TOKEN": HOSTILE_TOKEN}, merged={}
    )
    assert problems
    assert not credential_checks.validate("livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN}, merged={})


def test_the_test_reports_what_the_agent_saw():
    _states(pro="attached", livepatch_state="enabled", kernel_patch="applied")
    result = credential_checks.run("livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    assert result.ok and "Livepatch enabled" in result.words and "kernel applied" in result.words
    assert credential_checks.livepatch_state()["label"] == "on"
    _states(pro="not-attached")
    assert credential_checks.livepatch_state()["label"] == "not attached"


def test_the_token_waits_for_a_board_member(admin):
    """The same rules as the email relay (D136): a board member's approval at
    the High security level, a 24-hour notice the board may refuse at Medium
    (the default) and Low (D111); never in use at once."""

    _with_mfa(make_member(board=True))
    email = credentials.board_terms(credentials.BY_KEY["smtp2go"], admin)
    assert credentials.board_terms(credentials.BY_KEY["livepatch"], admin)[:2] == email[:2]
    assert email[:2] == (0, 24)  # Medium
    change = credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    assert (change.approvals_needed, change.wait_hours) == email[:2]
    credentials.forget()
    assert credentials.get("UBUNTU_PRO_TOKEN") != PRO_TOKEN


def test_turn_on_livepatch_hands_the_token_sealed(
    client, admin, agent_key, django_capture_on_commit_callbacks
):
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    credentials.forget()
    _mfa(client, admin)
    url = reverse("keys_service", args=["livepatch"])
    page = client.get(url).content.decode()
    assert "Kernel live patching" in page and PRO_TOKEN not in page
    # D-KEYS (2026-12-02): the worker seals the token; web queues it by id.
    with (
        mock.patch("core.tasks.seal_pro_token.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        client.post(url, {**CHECK, "action": "livepatch_on", "confirm": "on"})
    task = HostTask.objects.get(kind="livepatch_on")
    assert task.state == "sealing" and task.sealed_input == ""
    assert defer.call_args.kwargs == {"task_id": task.pk}
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "requested"
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == PRO_TOKEN
    assert PRO_TOKEN not in task.summary


def test_detaching_needs_a_board_member(client, admin, agent_key):
    _with_mfa(make_member(board=True))
    _states(pro="attached", livepatch_state="enabled")
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    _mfa(client, admin)
    client.post(
        reverse("keys_service", args=["livepatch"]),
        {**CHECK, "action": "livepatch_off", "confirm": "on"},
    )
    assert HostTask.objects.get(kind="livepatch_off").state == "approval"


def test_reapply_host_security_carries_the_saved_token(admin, agent_key):
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    credentials.forget()
    task = host_tasks.request_task(admin, "harden_host")
    assert task.state == "sealing" and task.sealed_input == ""  # the worker seals it
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "requested"
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == PRO_TOKEN


def test_reapply_host_security_without_a_token(admin, agent_key):
    assert host_tasks.request_task(admin, "harden_host").sealed_input == ""


def test_system_status_shows_kernel_live_patching(client, admin):
    _states(egress="active", pro="attached", livepatch_state="enabled")
    _mfa(client, admin)
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="kernel-live-patching"' in page


# --- Restart awareness ------------------------------------------------------------------


def _need_restart(hours_ago: float, pkgs: int = 3):
    since = int((timezone.now() - datetime.timedelta(hours=hours_ago)).timestamp())
    _states(reboot="yes", reboot_since=str(since), reboot_pkgs=str(pkgs))


def test_restart_needed_shows_and_alerts_after_a_day(client, admin):
    _need_restart(2)
    ok, detail = health._reboot_required()
    assert ok and "3 packages" in detail
    _mfa(client, admin)
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="reboot-needed"' in page and "3 packages" in page
    _need_restart(25)
    ok, detail = health._reboot_required()
    assert not ok and "Restart the server" in detail
    _states(reboot="no")
    assert health._reboot_required() == (True, "No restart needed")
    UpdateStatus.objects.filter(pk=1).update(host_security={})
    assert health._reboot_required() is None


def test_restart_the_server_now_and_tonight(client, admin, mailoutbox):
    _need_restart(30)
    _mfa(client, admin)
    url = reverse("server_reboot")
    assert "Restart needed" in client.get(url).content.decode()
    client.post(url, {"when": "now", "confirm": "restart"})
    assert not HostTask.objects.exists()
    client.post(url, {"when": "tonight", "confirm": "RESTART"})
    task = HostTask.objects.get()
    assert task.state == "scheduled" and task.run_after > timezone.now()
    # A second restart is refused while one is scheduled, so the page doesn't offer it.
    page = client.get(url).content.decode()
    assert "reboot-cancel-first" in page and 'name="confirm"' not in page
    # Scheduled tonight: other tasks still run, and the health check is quiet.
    host_tasks.request_task(admin, "health_check")
    assert health._reboot_required()[0] is True
    HostTask.objects.filter(kind="health_check").update(state="succeeded")
    client.post(url, {"action": "cancel"})
    task.refresh_from_db()
    assert task.state == "refused" and task.summary == "Canceled."
    client.post(url, {"when": "now", "confirm": "RESTART"})
    now = HostTask.objects.filter(kind="reboot_server").exclude(pk=task.pk).get()
    assert now.state == "requested" and now.run_after is None
    assert not HostTaskDecision.objects.filter(task=now).exists()  # no approval needed


def test_never_while_another_task_runs(client, admin):
    host_tasks.request_task(admin, "health_check")
    _mfa(client, admin)
    client.post(reverse("server_reboot"), {"when": "now", "confirm": "RESTART"})
    assert not HostTask.objects.filter(kind="reboot_server").exists()
    UpdateStatus.objects.update_or_create(pk=1, defaults={"state": "running"})
    HostTask.objects.update(state="succeeded")
    client.post(reverse("server_reboot"), {"when": "now", "confirm": "RESTART"})
    assert not HostTask.objects.filter(kind="reboot_server").exists()


def test_only_sysadmins_restart_the_server(client):
    board = _with_mfa(make_member(board=True))
    _mfa(client, board)
    assert client.get(reverse("server_reboot")).status_code == 403
    assert client.post(reverse("server_reboot"), {"confirm": "RESTART"}).status_code == 403


def test_the_plain_start_button_refuses_a_restart(admin):
    with pytest.raises(host_tasks.HostTaskRefused):
        host_tasks.request_task(admin, "reboot_server")
    assert browser_ops.GUARDED["reboot_server"].word == "RESTART"


# --- The agent's side ---------------------------------------------------------------

HARNESS = r"""
set -euo pipefail
APP_DIR="$1"
COMPOSE=(docker compose -f docker-compose.yml)
HOST_TASK_LOG="$APP_DIR/tasks.log"
source "$2"
psql_run() {
  local sql
  sql="$(cat)"
  { printf 'ARGS:'; printf ' [%s]' "$@"; printf '\nSQL: %s\n' "$sql"; } >>"$APP_DIR/psql.log"
  case "$sql" in
    *"RETURNING id, kind"*) printf '%s\n' "$CLAIM" ;;
    *"core_hosttaskdecision"*) printf '%s\n' "${APPROVALS:-0}" ;;
  esac
  return 0
}
process_host_task
"""


def _agent(tmp_path, claim, **env):
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "ran.log"
    for name in ("reboot-server.sh", "server-secrets.sh", "harden-host.sh"):
        script = poc / name
        script.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{log}"\n')
        script.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text("#!/usr/bin/env bash\nexit 0\n")
    (bin_dir / "docker").chmod(0o755)
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", HARNESS, "agent", str(tmp_path), str(POC / "host-tasks.sh")],
        capture_output=True,
        text=True,
        env=child_env(
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "CLAIM": claim,
                "HOA_TASK_WORK_ROOT": str(tmp_path / "work"),
                "HOA_REBOOT_MARKER": str(tmp_path / "reboot-pending"),
                "HOA_PROC_STAT": str(tmp_path / "stat"),
                **env,
            }
        ),
        timeout=3 * 3600,
    )
    psql = (tmp_path / "psql.log").read_text() if (tmp_path / "psql.log").exists() else ""
    ran = log.read_text() if log.exists() else ""
    return result, psql, ran


@needs_bash
def test_agent_runs_a_restart_with_only_the_task_id(tmp_path):
    (tmp_path / "stat").write_text("btime 1\n")
    result, psql, ran = _agent(tmp_path, "21|reboot_server")
    assert result.returncode == 0, result.stderr
    assert ran == "reboot-server.sh 21\n" and "[state=succeeded]" in psql
    # A restart scheduled for tonight becomes a request only when due.
    assert "state = 'scheduled' AND run_after <= now()" in psql


@needs_bash
def test_after_the_boot_the_result_says_when_it_was_back(tmp_path):
    (tmp_path / "reboot-pending").write_text("21 1700000000\n")
    (tmp_path / "stat").write_text("cpu 1 2\nbtime 1700000100\n")
    _, psql, _ = _agent(tmp_path, "")
    assert "The server restarted and was back at " in psql and "[id=21]" in psql
    assert not (tmp_path / "reboot-pending").exists()


@needs_bash
def test_a_restart_given_up_is_said_on_the_task(tmp_path):
    (tmp_path / "reboot-pending").write_text("21 1700000000 given-up\n")
    (tmp_path / "stat").write_text("btime 1699999999\n")
    _, psql, _ = _agent(tmp_path, "")
    assert "The server was not restarted" in psql and "state = 'failed'" in psql
    assert "audited_at = NULL" in psql  # the audit log gets the failure too
    assert "[id=21]" in psql and not (tmp_path / "reboot-pending").exists()


@needs_bash
def test_before_the_boot_the_marker_stays(tmp_path):
    (tmp_path / "reboot-pending").write_text("21 1700000000\n")
    (tmp_path / "stat").write_text("btime 1699999999\n")
    _, psql, _ = _agent(tmp_path, "")
    assert "was back at" not in psql and (tmp_path / "reboot-pending").exists()


@needs_bash
def test_livepatch_kinds_map_to_fixed_actions(tmp_path):
    _, psql, ran = _agent(tmp_path, "22|livepatch_off", APPROVALS="0")
    assert ran == "" and "[state=refused]" in psql
    _, psql, ran = _agent(tmp_path, "23|livepatch_off", APPROVALS="1")
    assert ran == "server-secrets.sh livepatch-off\n"


def test_reboot_script_refuses_while_a_backup_runs_and_uses_no_input():
    text = (POC / "reboot-server.sh").read_text()
    assert "hoa-backup.service" in text and '[[ "$TASK" =~ ^[0-9]{1,18}$ ]]' in text
    assert "systemctl reboot" in text and "compose stop" not in text


def test_pro_token_never_on_a_command_line():
    lib = (POC / "lib.sh").read_text()
    body = lib.split("pro_attach_with_token_file() {", 1)[1].split("\n}\n", 1)[0]
    assert "--attach-config" in body and "pro attach $" not in body
    assert '[[ "$token" =~ ^[A-Za-z0-9]{16,64}$ ]]' in body
    assert "HOA_TASK_INPUT" in (POC / "harden-host.sh").read_text()


# --- Set up on the server, no token stored here ---------------------------------------


def test_livepatch_on_without_a_token_counts_as_set_up(client, admin):
    _states(pro="attached", livepatch_state="enabled", kernel_patch="nothing-to-apply")
    _mfa(client, admin)
    overview = client.get(reverse("keys_connections")).content.decode()
    assert 'data-key-service="livepatch"' in overview and "Set up on the server" in overview
    assert credentials.status("livepatch")["configured"]
    page = client.get(reverse("keys_service", args=["livepatch"])).content.decode()
    assert "Attached on the server; the token isn't stored in the portal" in page
    assert "Saving a token here is optional" in page
    assert "Save the token above first" not in page
    assert "Not set" not in page


def test_livepatch_off_without_a_token_stays_not_configured(client, admin):
    for states in ({"pro": "not-attached"}, {"pro": "attached", "livepatch_state": "disabled"}, {}):
        _states(**states)
        _mfa(client, admin)
        overview = client.get(reverse("keys_connections")).content.decode()
        assert "Set up on the server" not in overview
        assert not credentials.status("livepatch")["configured"]
        page = client.get(reverse("keys_service", args=["livepatch"])).content.decode()
        assert "Not set" in page and "Save the token above first" in page


def test_a_stored_token_shows_as_set(client, admin):
    _states(pro="not-attached")
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    credentials.forget()
    _mfa(client, admin)
    page = client.get(reverse("keys_service", args=["livepatch"])).content.decode()
    assert "Save the token above first" not in page
