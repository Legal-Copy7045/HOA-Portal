"""The agent's side of D136 (infra/poc/host-tasks.sh with fakes): guarded
kinds run only with an approval on record, a sealed input is taken out of
the database before it is opened and reaches the fixed script on stdin only,
the R2 tasks get a numeric task id and nothing else, a kit goes back as
ciphertext. Plus the server helper's SCRAM verifier and static checks of the
new scripts (no value ever on a command line)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import sys
from pathlib import Path

import pytest

from core.tests import script_env as script_env_module
from core.tests.script_env import script_env

POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
TOKEN = "eyJ" + "TESTONLYfictionaltunneltoken" * 6


def _ss():
    spec = importlib.util.spec_from_file_location("server_secrets", POC / "server_secrets.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["server_secrets"] = module
    spec.loader.exec_module(module)
    return module


ss = _ss()

HARNESS = r"""
set -euo pipefail
APP_DIR="$1"
COMPOSE=(docker compose -f docker-compose.yml)
HOST_TASK_LOG="$APP_DIR/tasks.log"
export HOA_AGENT_PUB_DIR="${HOA_AGENT_PUB_DIR:-$APP_DIR/agent-pub}"
source "$2"
psql_run() {
  local sql
  sql="$(cat)"
  { printf 'ARGS:'; printf ' [%s]' "$@"; printf '\nSQL: %s\n' "$sql"; } >>"$APP_DIR/psql.log"
  case "$sql" in
    *"RETURNING id, kind"*) printf '%s\n' "$CLAIM" ;;
    *"core_hosttaskdecision"*) printf '%s\n' "${APPROVALS:-0}" ;;
    *"RETURNING old.sealed_input"*) printf '%s\n' "${SEALED:-}" ;;
    *"RETURNING old.payload"*) printf '%s\n' "${PAYLOAD:-}" ;;
    *"FROM core_setupmodeevent"*) printf '%s\n' "${SETUP_MODE:-}" ;;
    *"WHERE sealed_input <> ''"*) printf '%s\n' "${WAITING:-0}" ;;
  esac
  return 0
}
process_host_task
"""


def _script(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def vm(tmp_path):
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    shutil.copy(POC / "server_secrets.py", poc / "server_secrets.py")
    log = tmp_path / "ran.log"
    record = (
        f'echo "$(basename "$0") $*" >> "{log}"\n'
        f'cat > "{tmp_path}/stdin.$$"; cat "{tmp_path}/stdin.$$" >> "{tmp_path}/stdin.log"\n'
        f'ls "${{HOA_TASK_WORK:-/nonexistent}}" >> "{tmp_path}/work.log" 2>&1 || true\n'
    )
    _script(
        poc / "server-secrets.sh",
        record
        + 'if [ "$1" = recovery-kit ]; then\n'
        + "  printf 'OAK-CREEK-RECOVERY-KIT v1\\nkdf: scrypt n=131072 r=8 p=1\\n"
        "made: 2026-11-29T10:00Z\\n-----BEGIN ENCRYPTED KIT-----\\nQUJD\\n"
        '-----END ENCRYPTED KIT-----\\n\' > "$HOA_TASK_WORK/kit.out"\n'
        + "fi\n"
        + 'echo "Done: $1."\n',
    )
    _script(poc / "file-store-move.sh", record + 'echo "Done: moved."\n')
    _script(poc / "agent-watchdog.sh", record + 'echo "repaired"\n')
    _script(poc / "health-timer.sh", record + 'echo "installed"\n')
    _script(poc / "send-test-copy.sh", record + 'echo "Done: masked copy."\n')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _script(bin_dir / "docker", f'echo "docker $*" >> "{tmp_path}/docker.log"\nexit 0\n')
    key = tmp_path / "agent-key.pem"
    pem = ss.keygen(str(key))
    return tmp_path, key, pem


def _seal(pem: str, text: str) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    pub = serialization.load_pem_public_key(pem.encode())
    blob = pub.encrypt(
        text.encode(),
        padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return "v1:" + base64.b64encode(blob).decode()


def _run(vm, claim, **extra):
    root, key, _ = vm
    env = script_env(
        {
            "PATH": f"{root}/bin:/usr/bin:/bin",
            "CLAIM": claim,
            "HOA_AGENT_KEY": str(key),
            "HOA_TASK_WORK_ROOT": str(root / "work"),
            "HOA_HOST_PYTHON": sys.executable,
            "HOA_BACKUP_KEY": str(root / "backup.key"),
            **extra,
        }
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", HARNESS, "agent", str(root), str(POC / "host-tasks.sh")],
        capture_output=True,
        text=True,
        env=env,
        timeout=3 * 3600,
    )
    psql = (root / "psql.log").read_text() if (root / "psql.log").exists() else ""
    return result, psql


def _read(root: Path, name: str) -> str:
    path = root / name
    return path.read_text() if path.exists() else ""


@needs_bash
@pytest.mark.parametrize(
    "kind",
    [
        "rotate_secret_key",
        "rotate_db_password",
        "rotate_kek",
        "replace_tunnel_token",
        "restore_secret_key",
        "files_remove_local",
        "recovery_kit",
        "restore_kit",
        "send_test_copy",  # D132: the masked copy to the test box
        "restart_record_chain",  # 0.88.0: a new records integrity run
    ],
)
def test_guarded_kinds_need_an_approval_on_record(vm, kind):
    root, _, _ = vm
    result, psql = _run(vm, f"7|{kind}", APPROVALS="0", SETUP_MODE="started")
    assert result.returncode == 0, result.stderr
    assert "[state=refused]" in psql and "approval" in psql
    assert _read(root, "ran.log") == ""


@needs_bash
@pytest.mark.parametrize(
    ("kind", "ran"),
    [
        ("rotate_secret_key", "server-secrets.sh rotate-secret-key\n"),
        ("rotate_db_password", "server-secrets.sh rotate-db-password\n"),
        ("rotate_kek", "server-secrets.sh rotate-kek\n"),
        ("tunnel_orphans", "server-secrets.sh tunnel-orphans\n"),
        ("repair_agent", "agent-watchdog.sh --repair\n"),
        ("repair_health_timer", "health-timer.sh \n"),
        ("files_to_r2", "file-store-move.sh to-r2 8\n"),
        ("files_to_local", "file-store-move.sh to-local 8\n"),
        ("files_remove_local", "file-store-move.sh remove-local 8\n"),
        ("send_test_copy", "send-test-copy.sh \n"),
    ],
)
def test_each_kind_maps_to_a_fixed_command(vm, kind, ran):
    root, _, _ = vm
    result, psql = _run(vm, f"8|{kind}", APPROVALS="1")
    assert result.returncode == 0, result.stderr
    assert _read(root, "ran.log") == ran
    assert "[state=succeeded]" in psql


@needs_bash
def test_the_token_is_taken_out_of_the_database_then_given_on_stdin(vm):
    root, _, pem = vm
    result, psql = _run(vm, "9|replace_tunnel_token", APPROVALS="1", SEALED=_seal(pem, TOKEN))
    assert result.returncode == 0, result.stderr
    assert "SET sealed_input = ''" in psql
    assert _read(root, "ran.log") == "server-secrets.sh replace-tunnel-token\n"
    assert _read(root, "stdin.log") == TOKEN
    # Never on a command line, in the docker calls, the task log or the result.
    assert TOKEN not in _read(root, "docker.log") and TOKEN not in psql
    assert TOKEN not in _read(root, "tasks.log")
    # The work folder is shredded afterwards.
    assert not list((root / "work").glob("task.*"))


@needs_bash
def test_a_missing_or_foreign_sealed_input_is_refused(vm):
    root, _, _ = vm
    _, psql = _run(vm, "10|replace_tunnel_token", APPROVALS="1", SEALED="")
    assert "[state=refused]" in psql and _read(root, "ran.log") == ""
    other = ss.keygen(str(root / "other.pem"))
    _, psql = _run(vm, "11|replace_tunnel_token", APPROVALS="1", SEALED=_seal(other, TOKEN))
    assert psql.count("[state=refused]") == 2 and _read(root, "ran.log") == ""
    _, psql = _run(vm, "12|replace_tunnel_token", APPROVALS="1", SEALED="v1:$(id)")
    assert psql.count("[state=refused]") == 3 and _read(root, "ran.log") == ""


@needs_bash
def test_restore_secret_key_runs_without_a_typed_key(vm):
    root, _, _ = vm
    result, _ = _run(vm, "13|restore_secret_key", APPROVALS="1", SEALED="")
    assert result.returncode == 0, result.stderr
    assert _read(root, "ran.log") == "server-secrets.sh restore-secret-key\n"
    assert _read(root, "stdin.log") == ""


@needs_bash
def test_a_recovery_kit_goes_back_as_ciphertext(vm):
    _, _, pem = vm
    result, psql = _run(vm, "14|recovery_kit", APPROVALS="1", SEALED=_seal(pem, "a b c d e f"))
    assert result.returncode == 0, result.stderr
    # EXP-003: the kit goes to psql on stdin (COPY), never as a -v value.
    assert "COPY kit_in (t) FROM STDIN;\nOAK-CREEK-RECOVERY-KIT v1\n" in psql
    assert "SET payload = (SELECT string_agg(t, E'\\n' ORDER BY n) FROM kit_in)" in psql
    assert "[kit=" not in psql
    args = "\n".join(line for line in psql.splitlines() if line.startswith("ARGS:"))
    assert "OAK-CREEK" not in args and "QUJD" not in args
    assert "a b c d e f" not in psql and "[state=succeeded]" in psql


@needs_bash
def test_restore_kit_gets_the_payload_in_its_work_folder(vm):
    root, _, pem = vm
    result, psql = _run(
        vm,
        "15|restore_kit",
        APPROVALS="1",
        SEALED=_seal(pem, "a b c d e f"),
        PAYLOAD="OAK-CREEK-RECOVERY-KIT v1",
        SETUP_MODE="started",
    )
    assert result.returncode == 0, result.stderr
    assert "SET payload = ''" in psql
    assert "payload" in _read(root, "work.log")
    assert _read(root, "stdin.log") == "a b c d e f"


@needs_bash
def test_an_unknown_kind_is_refused(vm):
    root, _, _ = vm
    _, psql = _run(vm, "16|rotate_audit_hash_key", APPROVALS="1")
    assert "[state=refused]" in psql and _read(root, "ran.log") == ""


def test_scram_verifier_matches_postgres_format():
    verifier = ss.scram("TESTONLY-password", salt=b"0123456789abcdef")
    _, keys = verifier.split("$", 2)[1:]
    assert verifier.startswith("SCRAM-SHA-256$4096:") and ":" in keys
    salted = hashlib.pbkdf2_hmac("sha256", b"TESTONLY-password", b"0123456789abcdef", 4096)
    server = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    assert keys.endswith(base64.b64encode(server).decode())
    assert "TESTONLY-password" not in verifier


def test_sealed_input_from_web_opens_with_the_agents_key(tmp_path, db):
    from django.utils import timezone

    from core import agent_seal
    from core.models import UpdateStatus

    key = tmp_path / "k.pem"
    pem = ss.keygen(str(key))
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"agent_public_key": pem, "agent_seen_at": timezone.now()}
    )
    assert ss.open_sealed(str(key), agent_seal.seal(TOKEN)).decode() == TOKEN


# --- Static checks of the new scripts ---------------------------------------------


def test_secrets_never_go_on_a_command_line():
    text = (POC / "server-secrets.sh").read_text()
    # New values go into .env through env_update (builtins), into Postgres as a
    # verifier, into web through the container's environment by name.
    assert 'env_update "$ENV_FILE" DJANGO_SECRET_KEY "$new"' in text
    # D-KEYS: the root key is the worker's alone, so the rotation runs there.
    assert "-e NEW_CREDENTIALS_KEK -e NEW_CREDENTIALS_WEB_KEK worker" in text
    assert "-e NEW_CREDENTIALS_KEK web" not in text
    assert "ALTER ROLE CURRENT_USER PASSWORD :'v';" in text
    assert 'echo "$new' not in text and "echo $new" not in text
    for line in text.splitlines():
        if "openssl rand" in line and not line.lstrip().startswith("#"):
            assert '="$(openssl rand' in line or "rotate_kek_to" in line


def test_the_drill_copy_never_opens_saved_keys():
    drill = (POC / "restore-drill.sh").read_text()
    assert 'export FILE_STORE_FORCE_LOCAL=true CREDENTIALS_KEK="" CREDENTIALS_WEB_KEK=""' in drill


def test_harden_host_installs_the_crypto_library():
    assert "python3-cryptography" in (POC / "harden-host.sh").read_text()


def test_no_move_files_script_remains():
    assert not (POC / "move-files-to-r2.sh").exists()
    assert os.path.exists(POC / "file-store-move.sh")


@needs_bash
@pytest.mark.parametrize("mode", ["", "completed", "ended_early"])
def test_restore_kit_is_refused_on_a_server_already_set_up(vm, mode):
    """EXP-002, the agent's own guard: only while the newest setup-mode
    record started it (or entered it again); nothing runs, nothing is taken."""
    root, _, pem = vm
    result, psql = _run(
        vm,
        "16|restore_kit",
        APPROVALS="1",
        SEALED=_seal(pem, "a b c d e f"),
        PAYLOAD="OAK-CREEK-RECOVERY-KIT v1",
        SETUP_MODE=mode,
    )
    assert result.returncode == 0, result.stderr
    assert "[state=refused]" in psql and "already set up" in psql
    assert _read(root, "ran.log") == ""
    assert "RETURNING old.sealed_input" not in psql and "RETURNING old.payload" not in psql


@needs_bash
def test_restore_kit_runs_when_setup_mode_was_entered_again(vm):
    root, _, pem = vm
    _, psql = _run(
        vm,
        "17|restore_kit",
        APPROVALS="1",
        SEALED=_seal(pem, "a b c d e f"),
        PAYLOAD="OAK-CREEK-RECOVERY-KIT v1",
        SETUP_MODE="reentered",
    )
    assert "[state=succeeded]" in psql and "restore-kit" in _read(root, "ran.log")


@needs_bash
def test_the_sealing_key_is_replaced_after_a_sealed_task(vm):
    """EXP-004: after a task that opened sealed input, a new key pair, its
    public half published; input sealed to the old key no longer opens."""
    root, key, pem = vm
    result, psql = _run(vm, "18|replace_tunnel_token", APPROVALS="1", SEALED=_seal(pem, TOKEN))
    assert result.returncode == 0, result.stderr
    new_pem = ss.pubkey(str(key))
    assert new_pem != pem and not (root / "agent-key.pem.rotate").exists()
    assert "UPDATE core_updatestatus SET agent_public_key = :'pem'" in psql
    assert f"[pem={new_pem.strip()}" in psql or f"[pem={new_pem}" in psql
    with pytest.raises(Exception):  # noqa: B017 (any refusal: the old key is gone)
        ss.open_sealed(str(key), _seal(pem, TOKEN))


@needs_bash
def test_the_key_is_kept_while_another_request_holds_sealed_input(vm):
    """Not replaced while a waiting request still holds input sealed to it:
    marked, and replaced on a later minute once nothing waits."""
    root, key, pem = vm
    _run(vm, "19|replace_tunnel_token", APPROVALS="1", SEALED=_seal(pem, TOKEN), WAITING="1")
    assert ss.pubkey(str(key)) == pem and (root / "agent-key.pem.rotate").exists()
    # The agent's next minute (publish_agent_key), with nothing waiting:
    subprocess.run(  # noqa: S603  # nosec B603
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
        check=True,
    )
    assert ss.pubkey(str(key)) != pem and not (root / "agent-key.pem.rotate").exists()


def test_host_backups_never_cover_the_agent_key():
    """EXP-004: backup.sh copies the database and the uploaded files only."""
    backup = (POC / "backup.sh").read_text()
    assert "/var/lib/hoa-portal" not in backup and "agent-key" not in backup


@needs_bash
def test_the_backup_key_id_is_published_never_the_key(vm):
    """EXP-002: the approver's "now" id for the backup key comes from the agent."""
    root, key, _ = vm
    (root / "backup.key").write_text("TESTONLYbackupkey" * 4 + "\n")
    result = subprocess.run(  # noqa: S603  # nosec B603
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
                "HOA_BACKUP_KEY": str(root / "backup.key"),
            }
        ),
        capture_output=True,
        text=True,
        timeout=3 * 3600,
    )
    assert result.returncode == 0, result.stderr
    psql = _read(root, "psql.log")
    assert f"[bid={ss.key_id('TESTONLYbackupkey' * 4)}]" in psql
    assert "TESTONLYbackupkey" not in psql


def _agent_sql(after: str) -> str:
    """The SQL heredoc that follows ``after`` in host-tasks.sh, with psql's
    :'name' variables as query parameters (run against the real schema)."""
    text = (POC / "host-tasks.sh").read_text()
    start = text.index("<<'SQL'", text.index(after)) + len("<<'SQL'")
    start = text.index("\n", start) + 1
    if text[start:].lstrip().startswith("||"):  # the heredoc line's "\ || echo ..."
        start = text.index("\n", start) + 1
    end = text.index("\nSQL\n", start)
    sql = text[start:end].rstrip().rstrip(";")
    import re

    return re.sub(r":'([a-z]+)'", r"%(\1)s", sql)


@needs_bash
def test_a_refused_restore_kit_is_cleared_by_the_agent(vm):
    """0.53.0 full check: every refusal records the row with its sealed
    passphrase and uploaded kit cleared, not left in the database."""
    _, _, pem = vm
    _, psql = _run(
        vm,
        "21|restore_kit",
        APPROVALS="1",
        SEALED=_seal(pem, "a b c d e f"),
        PAYLOAD="OAK-CREEK-RECOVERY-KIT v1",
        SETUP_MODE="completed",
    )
    finish = [s for s in psql.split("ARGS:") if "[state=refused]" in s]
    assert finish and "sealed_input = ''" in finish[0]
    assert "THEN payload ELSE '' END" in finish[0]


@pytest.mark.django_db
def test_a_refused_row_is_cleared_and_never_blocks_key_rotation():
    """The agent's own SQL on the real table: the refusal clears the sealed
    input and the kit; a finished row that still held sealed input (from an
    older agent) is not counted; an open request still is; a made kit keeps
    its payload until it is downloaded."""
    from django.db import connection

    from core.models import HostTask

    finish = _agent_sql("host_task_finish() {")
    waiting = _agent_sql("rotate_agent_key() {")
    task = HostTask.objects.create(
        kind="restore_kit",
        state="running",
        sealed_input="v1:TESTONLYsealed",
        payload="OAK-CREEK-RECOVERY-KIT v1",
    )
    with connection.cursor() as cur:
        cur.execute(finish, {"id": task.pk, "state": "refused", "summary": "Refused.", "tail": ""})
    task.refresh_from_db()
    assert (task.state, task.sealed_input, task.payload) == ("refused", "", "")

    HostTask.objects.create(kind="restore_kit", state="refused", sealed_input="v1:TESTONLYold")
    with connection.cursor() as cur:
        cur.execute(waiting)
        assert cur.fetchone()[0] == 0
    HostTask.objects.create(kind="replace_tunnel_token", state="approval", sealed_input="v1:x")
    with connection.cursor() as cur:
        cur.execute(waiting)
        assert cur.fetchone()[0] == 1

    kit = HostTask.objects.create(kind="recovery_kit", state="running", payload="KIT")
    with connection.cursor() as cur:
        cur.execute(finish, {"id": kit.pk, "state": "succeeded", "summary": "Done.", "tail": ""})
    kit.refresh_from_db()
    assert kit.payload == "KIT"


@needs_bash
def test_the_key_is_replaced_when_only_a_refused_row_held_sealed_input(vm):
    """The rotation query counts open requests only, so with a refused row
    left over the next minute still replaces the key."""
    root, key, pem = vm
    (root / "agent-key.pem.rotate").write_text("")
    text = (POC / "host-tasks.sh").read_text()
    assert "WHERE sealed_input <> ''\n   AND state IN ('approval', 'scheduled', 'input'," in text
    subprocess.run(  # noqa: S603  # nosec B603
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
        check=True,
    )
    assert ss.pubkey(str(key)) != pem and not (root / "agent-key.pem.rotate").exists()


def test_the_scripts_environment_keeps_only_the_loaders_variables(monkeypatch):
    """D160, the owner's runner: a Python from actions/setup-python outside
    /opt/hostedtoolcache starts only with LD_LIBRARY_PATH, so the script tests
    keep it (and nothing else from the test process), with the interpreter's
    own libpython directory added; a Python that cannot start fails the test
    with the reason, never as an empty result."""
    own = script_env_module.python_libdirs()
    monkeypatch.setenv("LD_LIBRARY_PATH", "/fictional/toolcache/lib")
    monkeypatch.setenv("HOA_NOT_FOR_SCRIPTS", "x")
    env = script_env({"PATH": "/usr/bin:/bin"})
    assert env == {
        "PATH": "/usr/bin:/bin",
        "LD_LIBRARY_PATH": os.pathsep.join(["/fictional/toolcache/lib", *own]),
    }
    monkeypatch.delenv("LD_LIBRARY_PATH")
    expected = {"PATH": "/usr/bin:/bin"}
    if own:
        expected["LD_LIBRARY_PATH"] = os.pathsep.join(own)
    assert script_env({"PATH": "/usr/bin:/bin"}) == expected
    monkeypatch.setattr(sys, "executable", "/bin/false")
    with pytest.raises(AssertionError, match="cannot start in the scripts' environment"):
        script_env({"PATH": "/usr/bin:/bin"})


def test_a_relocated_pythons_library_folder_is_added_for_the_loader(monkeypatch, tmp_path):
    """The owner's PC (0.57.0): the runner did not pass LD_LIBRARY_PATH to the
    tests, so setup-python's Python could not find libpython3.13.so.1.0. The
    interpreter's own library folder is added when it holds libpython, and
    only to LD_LIBRARY_PATH."""
    lib = tmp_path / "toolcache" / "lib"
    lib.mkdir(parents=True)
    (lib / "libpython3.13.so.1.0").write_bytes(b"")
    empty = tmp_path / "nolib"
    empty.mkdir()
    monkeypatch.setattr(script_env_module.sysconfig, "get_config_var", lambda name: str(empty))
    monkeypatch.setattr(script_env_module.sys, "base_prefix", str(tmp_path / "toolcache"))
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.setenv("HOA_NOT_FOR_SCRIPTS", "x")
    assert script_env_module.python_libdirs() == [str(lib)]
    assert script_env_module.loader_env() == {"LD_LIBRARY_PATH": str(lib)}
    monkeypatch.setenv("LD_LIBRARY_PATH", "/already/there")
    assert script_env_module.loader_env() == {
        "LD_LIBRARY_PATH": os.pathsep.join(["/already/there", str(lib)])
    }
    monkeypatch.setattr(script_env_module.sys, "base_prefix", str(empty.parent / "none"))
    assert script_env_module.loader_env() == {"LD_LIBRARY_PATH": "/already/there"}
