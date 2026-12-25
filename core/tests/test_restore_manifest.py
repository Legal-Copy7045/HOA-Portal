"""CodeRabbit sweep, infra F001: every way of restoring a backup copies its signed
row-count manifest (D137), or the keyed checksum refuses the backup. The real
scripts run up to that check against a fake docker; nothing is restored.
Fictional data only."""

import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
import sys
from pathlib import Path

import pytest

from core.child_env import child_env

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
STAMP = "2026-11-20T0230Z"


def _script(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


def _sign(server: Path) -> None:
    backup, key = server / "backups" / STAMP, server / "backup.key"
    subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "infra/poc/backup_mac.py", "sign", str(backup), str(key), STAMP],
        check=True,
    )


@pytest.fixture
def server(tmp_path):
    """A server's folder with one signed backup, on it and off-site."""
    app = tmp_path / "app"
    shutil.copytree("infra/poc", app / "infra/poc")
    (app / "VERSION").write_text("0.150.0\n")
    (app / ".env").write_text(
        "HOA_DB_NAME=hoa\nHOA_OWNER_DB_USER=owner\nHOA_OWNER_DB_PASSWORD=x\nHOA_APP_DB_USER=app\n"
    )
    key = tmp_path / "backup.key"
    key.write_text("test-only-backup-key\n")
    backup = tmp_path / "backups" / STAMP
    backup.mkdir(parents=True)
    for name in ("db.dump.enc", "files.tar.enc", "SHA256SUMS"):
        (backup / name).write_bytes(b"x" * 64)
    (backup / "MANIFEST.json").write_text('{"format": "test"}')
    (backup / "APP_VERSION").write_text("0.150.0-abc1234\n")
    _sign(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _script(bin_dir / "id", "echo 0\n")
    _script(
        bin_dir / "mktemp",
        '[[ "$*" == *"/root/"* ]] || exec /usr/bin/mktemp "$@"\n'
        f'exec /usr/bin/mktemp -d "{tmp_path}/work.XXXXXX"\n',
    )
    _docker(tmp_path)
    return tmp_path


def _docker(server: Path, *cases: str) -> None:
    """The fake docker: off-site, the same files under their names in the
    bucket; then ``cases``; anything else is refused."""
    backup = server / "backups" / STAMP
    _script(
        server / "bin/docker",
        'all="$*"\ncase "$all" in\n'
        f"  *'pull_backup --list'*) echo {STAMP} ;;\n"
        f"  *'pull_backup --name'*) cat \"{backup}/${{all##*{STAMP}-}}\" ;;\n"
        + "".join(f"  {case} ;;\n" for case in cases)
        + "  *) exit 1 ;;\nesac\n",
    )


def _run(server: Path, script: str, *args: str):
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(server / "app/infra/poc" / script), *args],
        capture_output=True,
        text=True,
        timeout=3 * 3600,
        env=child_env(
            {
                "PATH": f"{server}/bin:/usr/bin:/bin",
                "HOA_BACKUP_DIR": str(server / "backups"),
                "HOA_BACKUP_KEY": str(server / "backup.key"),
            }
        ),
    )


@needs_bash
@pytest.mark.parametrize("where", ["--local", "--offsite"])
def test_a_live_restore_brings_the_signed_manifest(server, where):
    result = _run(server, "restore-portal.sh", where, STAMP)
    assert "MANIFEST.json is missing" not in result.stderr
    # Past the keyed checksum; the fake database then reads nothing.
    assert "Made by release 0.150.0-abc1234" in result.stdout, result.stderr
    assert "does not decrypt or read" in result.stderr


@needs_bash
def test_the_offsite_drill_brings_the_signed_manifest(server):
    result = _run(server, "restore-drill.sh", "--from-offsite")
    assert f"Backup made at: {STAMP}" in result.stdout, result.stderr


@needs_bash
def test_a_large_backup_is_read_to_its_end(server):
    """SIR-611: pg_restore -l stops after the table of contents. A dump bigger
    than the pipe still passes, and one it cannot read is still refused."""
    folder = server / "backups" / STAMP
    openssl = "openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -pass"
    subprocess.run(  # noqa: S603  # nosec B603
        [*openssl.split(), f"file:{server / 'backup.key'}", "-out", str(folder / "db.dump.enc")],
        input=b"PGDMP" + b"x" * 4_000_000,
        check=True,
    )
    _sign(server)
    inside = '*\'exec -T postgres\'*) while [ "$1" != postgres ]; do shift; done; shift; "$@"'
    _docker(server, inside)
    _script(server / "bin/pg_restore", 'exec head -c 5 >"$0.read"\n')
    result = _run(server, "restore-portal.sh", "--local", STAMP)
    assert (server / "bin/pg_restore.read").read_text() == "PGDMP"
    assert "the database in the backup does not decrypt" not in result.stderr
    assert "the files in the backup do not decrypt" in result.stderr  # the next check
    _script(server / "bin/pg_restore", "exit 1\n")
    result = _run(server, "restore-portal.sh", "--local", STAMP)
    assert "the database in the backup does not decrypt" in result.stderr


@needs_bash
def test_the_drill_says_when_there_is_no_backup(server):
    shutil.rmtree(server / "backups" / STAMP)
    result = _run(server, "restore-drill.sh")
    assert result.returncode and "No backup found" in result.stderr


@needs_bash
def test_a_manifest_that_did_not_arrive_is_still_refused(server):
    (server / "backups" / STAMP / "MANIFEST.json").unlink()
    result = _run(server, "restore-portal.sh", "--offsite", STAMP)
    assert result.returncode and "MANIFEST.json is missing" in result.stderr
    assert "Made by release" not in result.stdout
