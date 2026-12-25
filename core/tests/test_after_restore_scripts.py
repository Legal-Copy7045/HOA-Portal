"""The server side of the review of 2026-12-25 (backups, updates, recovery kit):

* a restore marks the database as restored before the worker starts, so
  automatic payments and reminders wait (core/restored.py);
* an update that changes the database takes a backup first, by itself, and
  stops with nothing changed when that backup fails;
* the recovery kit carries the two server keys the restored records are read
  with, and a kit restore puts them in place.

The scripts cannot run here (no Docker): their text and small parts are
checked, as the other server-script tests do."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess  # nosec B404 - runs bash -n on the checked-in server scripts
import sys
from pathlib import Path

import pytest

from core.child_env import child_env

ROOT = Path(__file__).resolve().parents[2]
POC = ROOT / "infra" / "poc"
BASH = shutil.which("bash")

# Fictional, split so no file holds a key-shaped string.
BKEY = "TESTONLYbackupkey" * 4
KEK = "TESTONLYkek" * 4
AUDIT = "TESTONLYaudithash" * 3
BOOKS = "TESTONLYbookspackage" * 3


def _load_server_secrets():
    spec = importlib.util.spec_from_file_location("server_secrets", POC / "server_secrets.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["server_secrets"] = module
    spec.loader.exec_module(module)
    return module


ss = _load_server_secrets()


def _bash(script: str, *args):
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", script, "bash", *map(str, args)],
        env=child_env({"PATH": "/usr/bin:/bin"}),
        capture_output=True,
        text=True,
        timeout=60,
    )


# --- Restore -------------------------------------------------------------------------------


def test_a_restore_marks_the_database_before_the_worker_starts():
    text = (POC / "restore-portal.sh").read_text()
    loaded = text.index('load_backup "$SRC" ||')
    marked = text.index('manage_owner mark_restored --backup "$STAMP"')
    started = text.index("start_portal || {")
    assert loaded < marked < started
    # A mark that cannot be written stops the restore (the safety backup is put back).
    assert re.search(r'mark_restored --backup "\$STAMP" >/dev/null \\\n  \|\| \{ echo "ERROR', text)
    # Putting the safety backup back is not a restore to an older time: no hold then.
    assert text.count("mark_restored") == 1


def test_the_recovery_guide_no_longer_says_missing_payments_record_themselves():
    guide = (ROOT / "docs" / "disaster-recovery.md").read_text()
    assert "are picked up by the daily" not in guide
    assert "Resume automatic jobs" in guide and "on hold" in guide


# --- Update --------------------------------------------------------------------------------


def test_an_update_that_changes_the_database_backs_up_before_the_code_moves():
    text = (POC / "update-portal.sh").read_text()
    backup = text.index('bash "$APP_DIR/infra/poc/backup.sh"')
    moved = text.index('g merge --ff-only --quiet "$TARGET"')
    assert backup < moved < text.index('bash "$APP_DIR/infra/poc/start-portal.sh"')
    block = text[text.index("# A release that changes the database") : moved]
    assert "'*/migrations/*.py'" in block  # only when a migration came or changed
    assert 'stop 18 backup-failed "The backup before the update failed' in block
    # A complete copy on the server is enough: the words backup.sh ends with then.
    enough = re.search(r"grep -qE '([^']+)'", block)[1]
    backup_words = (POC / "backup.sh").read_text()
    assert all(part in backup_words for part in enough.split("|"))
    assert "--keep" not in block  # an ordinary backup: the schedule cleans it up


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_a_failed_backup_before_an_update_is_said_in_plain_words():
    words = _bash('source "$1"; update_reason_message 18 backup-failed v1 v2', POC / "lib.sh")
    assert words.returncode == 0, words.stderr
    assert "takes a backup first, and that backup failed. Nothing was changed." in words.stdout
    for word in ("sudo", "docker", "infra/poc", ".sh"):  # D117: no command in these words
        assert word not in words.stdout
    # The reason counts only with its own code.
    other = _bash('source "$1"; update_reason_message 1 backup-failed v1 v2', POC / "lib.sh")
    assert "that backup failed" not in other.stdout


# --- Recovery kit --------------------------------------------------------------------------


def test_the_kit_carries_the_keys_the_restored_records_are_read_with():
    records = {"AUDIT_HASH_KEY": AUDIT, "BOOKS_PACKAGE_KEY": BOOKS}
    note = ss.kit_note({"made": "2026-12-25T10:00Z"}, BKEY, KEK, None, records)
    armored = ss.encrypt_kit(note, "correct horse battery staple again", "2026-12-25T10:00Z")
    assert AUDIT not in armored and BOOKS not in armored  # only inside the encrypted note
    opened = ss.kit_secrets(ss.decrypt_kit(armored, "correct horse battery staple again"))
    assert opened == {"BACKUP_ENCRYPTION_KEY": BKEY, "CREDENTIALS_KEK": KEK, **records}
    # Still left out on purpose (the owner's decision): the Django secret key.
    assert "SECRET_KEY:" not in note and "The Django secret key" in note


def test_an_older_kit_or_server_without_those_keys_still_works():
    note = ss.kit_note({"made": "2026-12-25T10:00Z"}, BKEY, KEK)
    assert set(ss.kit_secrets(note)) == {"BACKUP_ENCRYPTION_KEY", "CREDENTIALS_KEK"}
    partial = ss.kit_note({}, BKEY, KEK, None, {"AUDIT_HASH_KEY": AUDIT})
    assert "AUDIT_HASH_KEY" not in partial  # both or none


def test_a_kit_with_one_record_key_or_a_malformed_one_is_refused():
    note = ss.kit_note({}, BKEY, KEK, None, {"AUDIT_HASH_KEY": AUDIT, "BOOKS_PACKAGE_KEY": BOOKS})
    with pytest.raises(ss.Refused):
        ss.kit_secrets(note.replace(f"BOOKS_PACKAGE_KEY: {BOOKS}\n", ""))
    with pytest.raises(ss.Refused):
        ss.kit_secrets(note.replace(AUDIT, "too short"))


def test_kit_make_reads_the_record_keys_from_the_servers_env(tmp_path, monkeypatch):
    import io
    import json

    (tmp_path / "facts.json").write_text(json.dumps({"made": "2026-12-25T10:00Z"}))
    (tmp_path / "key").write_text(BKEY + "\n")
    (tmp_path / ".env").write_text(
        f"CREDENTIALS_KEK={KEK}\nAUDIT_HASH_KEY={AUDIT}\nBOOKS_PACKAGE_KEY={BOOKS}\n"
    )
    phrase = "correct horse battery staple again\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(phrase))
    args = ["server_secrets.py", "kit-make"]
    args += [str(tmp_path / n) for n in ("facts.json", "key", ".env", "kit.out")]
    assert ss.main(args) == 0
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(phrase))
    monkeypatch.setattr(sys, "stdout", out)
    assert ss.main(["server_secrets.py", "kit-open", str(tmp_path / "kit.out")]) == 0
    assert f"AUDIT_HASH_KEY={AUDIT}\n" in out.getvalue()
    assert f"BOOKS_PACKAGE_KEY={BOOKS}\n" in out.getvalue()


def test_a_kit_restore_puts_the_record_keys_in_place_before_the_backup_is_restored():
    text = (POC / "server-secrets.sh").read_text()
    body = text[text.index("restore_kit() {") : text.index('case "${1:-}" in')]
    assert "AUDIT_HASH_KEY=*|BOOKS_PACKAGE_KEY=*)" in body
    write = body.index('env_update "$ENV_FILE" "${records[@]}"')
    assert body.index('ENV_COPY="$(env_backup "$ENV_FILE" restore-kit)"') < write
    assert write < body.index('rotate_kek_to "$kek"')  # web and worker restart after it
    assert 'if [ "${#records[@]}" -eq 4 ]' in body  # both keys, or none


# --- Restore page: a backup older than the last key rotation -------------------------------


@pytest.mark.django_db
def test_a_backup_older_than_the_last_key_rotation_is_marked_on_the_restore_page(client):
    import datetime
    import time

    from django.urls import reverse
    from django.utils import timezone

    from community.models import Role
    from community.tests.factories import make_member
    from core import backup_points
    from core.models import HostTask, UpdateStatus

    admin = make_member(roles=[Role.SYSADMIN])
    now = timezone.now()
    before = (now - datetime.timedelta(days=3)).strftime("%Y-%m-%dT%H%MZ")
    after = (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%dT%H%MZ")
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "agent_seen_at": now,
            "backup_points": {
                "at": now.isoformat(),
                "local": [
                    {"stamp": s, "size_kb": 5300, "version": "0.44.0-abc1234", "kept": False}
                    for s in (before, after)
                ],
                "offsite": [],
                "offsite_at": now.isoformat(),
            },
        },
    )
    client.force_login(admin)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    url = reverse("backup_restore")
    assert backup_points.keys_changed_at() is None
    assert "data-keys-lost" not in client.get(url).content.decode()  # never rotated: no warning

    HostTask.objects.create(
        kind=HostTask.Kind.ROTATE_KEK,
        requested_by=admin,
        state=HostTask.State.SUCCEEDED,
        finished_at=now - datetime.timedelta(days=1),
    )
    page = client.get(url).content.decode()
    assert page.count("data-keys-lost") == 1  # the older backup only
    assert "every saved key has to be entered again" in page
    marked = page.index("data-keys-lost")
    assert page.index(f"local:{before}") < marked < page.index(f"local:{after}") or (
        page.index(f"local:{after}") < page.index(f"local:{before}") < marked
    )
