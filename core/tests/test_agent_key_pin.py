"""0.61.0 review EXP-001, fixed in 0.63.0: the worker seals the saved Ubuntu
Pro token only to the key the server's agent wrote on the host (a file
mounted read-only into the worker alone), and only when the database holds
that same key. A key swapped in the database (as code inside web could) is
refused, audited, put on the incident timeline and emailed to the sysadmins;
the database refuses web's role any change to that column. Fictional keys
and token only."""

from __future__ import annotations

import shutil
import stat
import subprocess  # nosec B404 - runs the repository's own scripts
import sys
from pathlib import Path

import pytest
from django.core import mail
from django.db import connection

from audit.models import AuditEvent
from core import agent_seal, credentials, db_roles, host_tasks
from core.models import HostTask, OpsEvent, UpdateStatus
from core.tests.script_env import script_env
from core.tests.test_browser_ops_agent import BASH, HARNESS, POC, needs_bash
from core.tests.test_browser_ops_agent import vm as _vm
from core.tests.test_image_pins import load_compose
from core.tests.test_livepatch_reboot import PRO_TOKEN, ss
from core.tests.test_livepatch_reboot import admin as _admin
from core.tests.test_livepatch_reboot import agent_key as _agent_key

admin = _admin
agent_key = _agent_key
vm = _vm


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(agent_seal, "RECHECK_SECONDS", 0)


def _save_token(admin):
    credentials.save(admin, "livepatch", {"UBUNTU_PRO_TOKEN": PRO_TOKEN})
    credentials.forget()


def _swap_db_key(tmp_path) -> Path:
    """What code inside web could do: publish a key of its own choosing."""
    other = tmp_path / "attacker.pem"
    UpdateStatus.objects.filter(pk=1).update(agent_public_key=ss.keygen(str(other)))
    return other


# --- The worker's side ----------------------------------------------------------------


@pytest.mark.django_db
def test_a_key_swapped_in_the_database_gets_nothing(admin, agent_key, tmp_path):
    _save_token(admin)
    attacker = _swap_db_key(tmp_path)
    task = HostTask.objects.create(kind="livepatch_on", requested_by=admin, state="sealing")
    assert not host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "failed" and task.sealed_input == ""
    assert task.summary.startswith("Not run: The server's agent key does not match")
    assert PRO_TOKEN not in task.summary
    event = AuditEvent.objects.get(action="system.agent_key_mismatch")
    assert event.metadata == {"purpose": "livepatch_on"} and event.outcome == "denied"
    ops = OpsEvent.objects.get(key="agent_key")
    assert ops.kind == "host" and ops.state == "problem"
    pem = UpdateStatus.objects.get(pk=1).agent_public_key
    body = "".join(m.body + m.subject for m in mail.outbox)
    for text in (ops.message, str(event.metadata), body):
        assert "BEGIN PUBLIC KEY" not in text and pem.splitlines()[1] not in text
    assert ss.pubkey(str(attacker)) == pem  # the swap stayed, and got nothing


@pytest.mark.django_db
def test_reapply_host_security_goes_ahead_without_the_token_on_a_swapped_key(
    admin, agent_key, tmp_path
):
    _save_token(admin)
    _swap_db_key(tmp_path)
    task = HostTask.objects.create(kind="harden_host", requested_by=admin, state="sealing")
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "requested" and task.sealed_input == ""
    assert AuditEvent.objects.filter(action="system.agent_key_mismatch").count() == 1


@pytest.mark.django_db
def test_matching_file_and_database_seal_to_that_key(admin, agent_key, settings):
    # The file as the agent writes it (a trailing newline) still matches.
    Path(settings.AGENT_PUBLIC_KEY_FILE).write_text(ss.pubkey(str(agent_key)) + "\n\n")
    _save_token(admin)
    task = HostTask.objects.create(kind="livepatch_on", requested_by=admin, state="sealing")
    assert host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "requested"
    assert ss.open_sealed(str(agent_key), task.sealed_input).decode() == PRO_TOKEN
    assert not AuditEvent.objects.filter(action="system.agent_key_mismatch").exists()


@pytest.mark.django_db
def test_a_missing_file_refuses_livepatch_in_words(admin, agent_key, settings, tmp_path):
    settings.AGENT_PUBLIC_KEY_FILE = str(tmp_path / "absent" / "agent-key.pub")
    _save_token(admin)
    task = HostTask.objects.create(kind="livepatch_on", requested_by=admin, state="sealing")
    assert not host_tasks.seal_pro_token(task.pk)
    task.refresh_from_db()
    assert task.state == "failed" and task.sealed_input == ""
    assert "Re-apply host security" in task.summary and task.summary.startswith("Not run:")
    assert not AuditEvent.objects.filter(action="system.agent_key_mismatch").exists()


@pytest.mark.django_db
def test_a_file_that_is_not_a_key_is_refused(agent_key, settings):
    Path(settings.AGENT_PUBLIC_KEY_FILE).write_text("not a key\n")
    with pytest.raises(agent_seal.SealError, match="Re-apply host security"):
        agent_seal.seal_pinned(PRO_TOKEN, purpose="livepatch_on")


@pytest.mark.django_db
def test_the_agent_mid_rotation_is_read_again_before_it_counts(agent_key, settings, monkeypatch):
    """The agent writes the file a moment before the database: one pause and
    a second read, and a key that then matches is used without an alarm."""
    old_pem = UpdateStatus.objects.get(pk=1).agent_public_key
    new_key = Path(settings.AGENT_PUBLIC_KEY_FILE).with_name("new.pem")
    Path(settings.AGENT_PUBLIC_KEY_FILE).write_text(ss.keygen(str(new_key)))
    monkeypatch.setattr(agent_seal, "RECHECK_SECONDS", 0.01)

    def agent_catches_up(_seconds):
        UpdateStatus.objects.filter(pk=1).update(agent_public_key=ss.pubkey(str(new_key)))

    monkeypatch.setattr(agent_seal.time, "sleep", agent_catches_up)
    sealed = agent_seal.seal_pinned(PRO_TOKEN, purpose="livepatch_on")
    assert ss.open_sealed(str(new_key), sealed).decode() == PRO_TOKEN
    assert UpdateStatus.objects.get(pk=1).agent_public_key != old_pem
    assert not AuditEvent.objects.filter(action="system.agent_key_mismatch").exists()


def test_the_worker_seals_stored_secrets_only_through_the_pin():
    """The one place the worker seals a secret web cannot open."""
    source = Path("core/host_tasks.py").read_text()
    body = source.split("def seal_pro_token(", 1)[1].split("\ndef ", 1)[0]
    assert "agent_seal.seal_pinned(token" in body and "agent_seal.seal(" not in body


# --- The database -----------------------------------------------------------------------


def _column(role: str, column: str, privilege: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT has_column_privilege(%s, 'core_updatestatus', %s, %s)",
            [role, column, privilege],
        )
        return cursor.fetchone()[0]


def _table(role: str, privilege: str) -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT has_table_privilege(%s, 'core_updatestatus', %s)", [role, privilege])
        return cursor.fetchone()[0]


@pytest.mark.django_db
def test_web_role_cannot_write_the_agent_key(settings):
    role = settings.DB_APP_ROLE
    assert role, "tests must run with DB_APP_ROLE set"
    for _ in range(2):  # every migrate applies it again; idempotent
        assert not _column(role, "agent_public_key", "UPDATE")
        assert not _table(role, "DELETE") and not _table(role, "TRUNCATE")
        # Web still sets what it sets (System status) and reads everything.
        for column in ("state", "check_requested_at", "requested_by_id", "backup_points"):
            assert _column(role, column, "UPDATE"), column
        assert _column(role, "agent_public_key", "SELECT")
        assert _table(role, "INSERT")  # UpdateStatus.get() before the agent's first run
        db_roles.apply_runtime_grants()
    # The owner role (the agent's psql) keeps every right.
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        owner = cursor.fetchone()[0]
    assert _column(owner, "agent_public_key", "UPDATE")


# --- Compose: the worker alone, read-only ------------------------------------------------


def test_the_key_folder_is_mounted_read_only_into_the_worker_only():
    overlay = load_compose("docker-compose.tunnel.yml")["services"]
    base = load_compose("docker-compose.yml")
    mount = "/var/lib/hoa-portal/agent-pub:/run/hoa-agent:ro"
    assert mount in overlay["worker"]["volumes"]
    for name, spec in overlay.items():
        if name != "worker":
            assert "agent-pub" not in str(spec.get("volumes", "")), name
    assert "agent-pub" not in Path("docker-compose.yml").read_text()
    assert "agent-pub" not in str(base.get("x-app", ""))
    # The settings default is the file inside that mount.
    base_settings = Path("core/settings/base.py").read_text()
    assert 'env("AGENT_PUBLIC_KEY_FILE", default="/run/hoa-agent/agent-key.pub")' in base_settings


def test_server_scripts_make_the_folder_before_the_portal_starts():
    start = (POC / "start-portal.sh").read_text()
    made = start.index("install -d -m 755 /var/lib/hoa-portal/agent-pub")
    assert made < start.index('"${COMPOSE[@]}" up -d')
    assert "install -d -m 755 /var/lib/hoa-portal/agent-pub" in (POC / "harden-host.sh").read_text()


# --- The agent writes the file ------------------------------------------------------------


def _publish(root: Path, key: Path) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  # nosec B603
        [
            BASH,
            "-c",
            HARNESS.replace("process_host_task", "publish_agent_key"),
            "agent",
            str(root),
            str(POC / "host-tasks.sh"),
        ],
        env=script_env(
            {
                "PATH": f"{root}/bin:/usr/bin:/bin",
                "CLAIM": "",
                "HOA_AGENT_KEY": str(key),
                "HOA_HOST_PYTHON": sys.executable,
                "WAITING": "0",
                "HOA_BACKUP_KEY": str(root / "backup.key"),
            }
        ),
        capture_output=True,
        text=True,
        timeout=3 * 3600,
    )


@needs_bash
def test_publish_writes_the_public_file_atomically(vm):
    root, key, pem = vm
    result = _publish(root, key)
    assert result.returncode == 0, result.stderr
    folder = root / "agent-pub"
    pub = folder / "agent-key.pub"
    assert pub.read_text() == pem.strip() + "\n"
    assert stat.S_IMODE(pub.stat().st_mode) == 0o644
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    assert sorted(p.name for p in folder.iterdir()) == ["agent-key.pub"]  # no temp left
    assert "PRIVATE" not in pub.read_text()
    # Unchanged on the next minute: not rewritten.
    inode = pub.stat().st_ino
    assert _publish(root, key).returncode == 0
    assert pub.stat().st_ino == inode
    # After a sealed task the key is replaced: the file follows it.
    (root / "agent-key.pem.rotate").write_text("")
    assert _publish(root, key).returncode == 0
    new_pem = ss.pubkey(str(key))
    assert new_pem != pem and pub.read_text() == new_pem.strip() + "\n"
    assert pub.stat().st_ino != inode  # a new file renamed over the old one


def _function(name: str) -> str:
    text = (POC / "host-tasks.sh").read_text()
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def test_the_file_is_written_before_the_database_by_rename():
    publish = _function("publish_agent_key")
    assert publish.index("write_agent_public_file") < publish.index("SET agent_public_key")
    write = _function("write_agent_public_file")
    assert 'mktemp "$HOST_AGENT_PUB_DIR/' in write and 'mv -f "$tmp" "$file"' in write


SHELLCHECK = shutil.which("shellcheck") or shutil.which(
    "shellcheck", path=str(Path(sys.executable).parent)
)


@pytest.mark.skipif(SHELLCHECK is None, reason="shellcheck not installed")
def test_the_new_agent_functions_pass_shellcheck(tmp_path):
    script = tmp_path / "agent.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'HOST_AGENT_PUB_DIR="${HOA_AGENT_PUB_DIR:-/var/lib/hoa-portal/agent-pub}"\n'
        + _function("write_agent_public_file")
        + 'write_agent_public_file "$1"\n'
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [SHELLCHECK, "-s", "bash", str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout


# --- 0.63.0 review: rotation during a seal (BUG-003), one key folder (EXP-003) -------------


@pytest.mark.django_db
def test_a_slow_agent_is_read_again_for_about_ten_seconds(agent_key, settings, monkeypatch):
    """The database catches up only on the fourth read after the file: still
    no alarm, and the pauses add up to about 10 s at most."""
    new_key = Path(settings.AGENT_PUBLIC_KEY_FILE).with_name("slow.pem")
    Path(settings.AGENT_PUBLIC_KEY_FILE).write_text(ss.keygen(str(new_key)))
    monkeypatch.setattr(agent_seal, "RECHECK_SECONDS", 2.0)
    assert 8 <= agent_seal.RECHECK_SECONDS * agent_seal.RECHECK_TRIES <= 12
    pauses = []

    def slow_agent(seconds):
        pauses.append(seconds)
        if len(pauses) == 4:
            UpdateStatus.objects.filter(pk=1).update(agent_public_key=ss.pubkey(str(new_key)))

    monkeypatch.setattr(agent_seal.time, "sleep", slow_agent)
    sealed = agent_seal.seal_pinned(PRO_TOKEN, purpose="livepatch_on")
    assert ss.open_sealed(str(new_key), sealed).decode() == PRO_TOKEN
    assert pauses == [2.0] * 4
    assert not AuditEvent.objects.filter(action="system.agent_key_mismatch").exists()


@pytest.mark.django_db
def test_a_key_that_never_agrees_is_reported_after_the_last_try(
    agent_key, settings, monkeypatch, tmp_path
):
    _swap_db_key(tmp_path)
    monkeypatch.setattr(agent_seal, "RECHECK_SECONDS", 2.0)
    pauses = []
    monkeypatch.setattr(agent_seal.time, "sleep", pauses.append)
    with pytest.raises(agent_seal.SealError, match="does not match"):
        agent_seal.seal_pinned(PRO_TOKEN, purpose="livepatch_on")
    assert len(pauses) == agent_seal.RECHECK_TRIES
    assert AuditEvent.objects.filter(action="system.agent_key_mismatch").count() == 1


@pytest.mark.django_db
def test_a_task_being_sealed_holds_up_key_rotation():
    """rotate_agent_key's own query on the real table: a task in the
    worker's 'sealing' state (no sealed input yet) counts as waiting."""
    from core.tests.test_browser_ops_agent import _agent_sql

    waiting = _agent_sql("rotate_agent_key() {")
    HostTask.objects.create(kind="livepatch_on", state="succeeded", sealed_input="")
    with connection.cursor() as cur:
        cur.execute(waiting)
        assert cur.fetchone()[0] == 0
    HostTask.objects.create(kind="livepatch_on", state="sealing", sealed_input="")
    with connection.cursor() as cur:
        cur.execute(waiting)
        assert cur.fetchone()[0] == 1


AGENT_PUB = "/var/lib/hoa-portal/agent-pub"


def test_one_fixed_key_folder_everywhere():
    """EXP-003: the agent's folder is a fixed path, never derived from the
    key's own path, and the compose mount and both setup scripts name it."""
    agent = (POC / "host-tasks.sh").read_text()
    assert f'HOST_AGENT_PUB_DIR="${{HOA_AGENT_PUB_DIR:-{AGENT_PUB}}}"' in agent
    assert 'dirname "$HOST_AGENT_KEY")/agent-pub' not in agent
    overlay = load_compose("docker-compose.tunnel.yml")["services"]
    assert f"{AGENT_PUB}:/run/hoa-agent:ro" in overlay["worker"]["volumes"]
    for script in ("harden-host.sh", "start-portal.sh"):
        assert f"install -d -m 755 {AGENT_PUB}\n" in (POC / script).read_text(), script
    import re

    for name in ("host-tasks.sh", "harden-host.sh", "start-portal.sh"):
        found = set(re.findall(r"/[\w./-]*agent-pub\b", (POC / name).read_text()))
        assert found == {AGENT_PUB}, (name, found)
    compose = Path("docker-compose.tunnel.yml").read_text()
    assert set(re.findall(r"/[\w./-]*agent-pub\b", compose)) == {AGENT_PUB}


@pytest.mark.skipif(SHELLCHECK is None, reason="shellcheck not installed")
def test_the_rotation_function_passes_shellcheck(tmp_path):
    script = tmp_path / "rotate.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'HOST_AGENT_KEY="${HOA_AGENT_KEY:-/var/lib/hoa-portal/agent-key.pem}"\n'
        'HOST_PYTHON="${HOA_HOST_PYTHON:-python3}"\nAPP_DIR=/opt/hoa\n'
        "psql_run() { cat >/dev/null; echo 0; }\n"
        + _function("rotate_agent_key")
        + "rotate_agent_key\n"
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [SHELLCHECK, "-s", "bash", str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout
