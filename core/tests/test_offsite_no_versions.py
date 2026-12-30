"""D-OFFSITE-NO-VERSIONS: the off-site clean-up works on a store without versions that still
names one for each object (Cloudflare R2), and says what really went wrong when it fails."""

from __future__ import annotations

import contextlib
import io
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.utils import OperationalError

from core import backup_schedule, offsite
from core.tests.script_env import script_env
from core.tests.test_offsite_prune_lock import _Refusal

STAMP = "2026-11-01T0230Z"


class _R2:
    """Names a version when asked about an object; refuses every request that names one."""

    def __init__(self, refuse=""):
        self.refuse = refuse
        self.stored = {f"{offsite.PREFIX}{STAMP}-{name}" for name in offsite.BACKUP_FILES}

    def get_paginator(self, _name):
        raise _Refusal("NotImplemented")

    def head_object(self, Bucket, Key):
        if Key not in self.stored:
            raise _Refusal("404")
        return {"VersionId": "7e1f"}

    def delete_object(self, Bucket, Key, VersionId=None):
        if VersionId is not None:
            raise _Refusal("NotImplemented")
        if self.refuse:
            raise _Refusal(self.refuse)
        self.stored.discard(Key)
        return {}


def _use(monkeypatch, client):
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "listed", lambda: ([STAMP], frozenset(), []))
    monkeypatch.setattr(backup_schedule, "plan_for", lambda *a, **k: [STAMP])


def test_a_backup_goes_from_a_store_without_versions(monkeypatch):
    client = _R2()
    _use(monkeypatch, client)
    assert offsite.remove_backup(STAMP) == (1, 0)
    assert not client.stored


@pytest.mark.django_db
def test_a_copy_still_under_the_lock_is_no_failure(monkeypatch, capsys):
    client = _R2(refuse="ObjectLockedByBucketPolicy")
    _use(monkeypatch, client)
    call_command("prune_offsite_backups")
    assert "0 removed, 1 kept by the bucket's lock" in capsys.readouterr().out
    assert len(client.stored) == len(offsite.BACKUP_FILES)


def test_a_store_that_hides_instead_of_deleting_counts_as_kept(monkeypatch):
    client = _R2()
    _use(monkeypatch, client)
    monkeypatch.setattr(
        client, "delete_object", lambda Bucket, Key, VersionId=None: _hide(VersionId)
    )
    assert offsite.remove_backup(STAMP) == (0, 1)


def _hide(version):
    if version:
        raise _Refusal("NotImplemented")
    return {"DeleteMarker": True}


@pytest.mark.django_db
def test_a_refusal_for_another_reason_is_named(monkeypatch, capsys):
    _use(monkeypatch, _R2(refuse="SlowDown"))
    with pytest.raises(SystemExit) as stopped:
        call_command("prune_offsite_backups")
    assert stopped.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: the off-site clean-up stopped after removing 0")
    assert "Off-site removal failed: SlowDown" in out


@pytest.mark.django_db
def test_a_list_that_cannot_be_read_is_named(monkeypatch, capsys):
    _use(monkeypatch, _R2())

    def unread():
        raise offsite.OffsiteError("Off-site listing failed: InvalidAccessKeyId")

    monkeypatch.setattr(offsite, "listed", unread)
    with pytest.raises(SystemExit):
        call_command("prune_offsite_backups")
    assert "could not be checked (Off-site listing failed: InvalidAccessKeyId)" in (
        capsys.readouterr().out
    )


# --- The server's side (infra/poc/prune-backups.sh) -------------------------------------------


def _clean_up(tmp_path, answers, first=""):
    """Run the script; the off-site command answers with each (exit code, words) in turn."""
    app = tmp_path / "app"
    poc = app / "infra" / "poc"
    poc.mkdir(parents=True)
    shutil.copy(Path("infra/poc/prune-backups.sh"), poc / "prune-backups.sh")
    (tmp_path / "backups").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for n, (code, words) in enumerate(answers, start=1):
        (tmp_path / f"answer{n}").write_text(
            f"echo {words!r}\nexit {code}\n" if words else f"exit {code}\n"
        )
    if first:
        (tmp_path / "answer1").write_text(first + (tmp_path / "answer1").read_text())
    asked = tmp_path / "asked"
    docker = (
        f'case "$*" in *prune_offsite_backups*) echo x >>"{asked}"; '
        f'. "{tmp_path}/answer$(grep -c x "{asked}")";; esac\n'
    )
    for name, body in (("id", "echo 0\n"), ("docker", docker)):
        (bin_dir / name).write_text("#!/usr/bin/env bash\n" + body)
        (bin_dir / name).chmod(0o755)
    done = subprocess.run(  # noqa: S603  # nosec B603
        [shutil.which("bash"), str(poc / "prune-backups.sh")],
        capture_output=True,
        text=True,
        env=script_env(
            {
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "HOA_BACKUP_DIR": str(tmp_path / "backups"),
                "PRUNE_RETRY_SECONDS": "0",
            }
        ),
        timeout=3 * 3600,
    )
    return done, asked.read_text().count("x")


RESULT = "Off-site: 9 backups, 0 removed, 0 kept by the lock."


def test_a_clean_up_that_had_finished_is_no_failure(tmp_path):
    """The live failure of 2026-12-30: the result was there, and then a silent exit code.
    Tried again, it could remove a second night's worth in one task."""
    done, asked = _clean_up(tmp_path, [(137, RESULT)])
    assert done.returncode == 0 and asked == 1
    assert RESULT in done.stdout and "had finished" in done.stdout
    assert "ERROR" not in done.stdout + done.stderr


def test_a_hold_made_during_the_wait_stops_the_second_try(tmp_path):
    hold = f'touch "{tmp_path}/backups/HOLD"\n'
    done, asked = _clean_up(tmp_path, [(137, "")], first=hold)
    assert done.returncode == 0 and asked == 1
    assert "a HOLD file exists" in done.stdout


def test_a_database_that_does_not_answer_is_not_taken_for_not_set_up(monkeypatch):
    def down(self):
        raise OperationalError("a private detail")

    monkeypatch.setattr(BaseDatabaseWrapper, "ensure_connection", down)
    out = io.StringIO()
    with pytest.raises(OperationalError):
        call_command("prune_offsite_backups", stdout=out, skip_checks=True)
    assert out.getvalue().startswith("ERROR: the off-site clean-up failed (OperationalError).")
    assert "not set up" not in out.getvalue()


@pytest.mark.django_db
def test_an_unforeseen_failure_is_named_by_its_kind(monkeypatch):
    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "same_storage", contextlib.nullcontext)

    def broken():
        raise ValueError("a private detail")

    monkeypatch.setattr(offsite, "listed", broken)
    out = io.StringIO()
    with pytest.raises(ValueError):
        call_command("prune_offsite_backups", stdout=out)
    assert out.getvalue().startswith("ERROR: the off-site clean-up failed (ValueError).")
    assert "private" not in out.getvalue()


def test_a_clean_up_cut_off_once_is_tried_again(tmp_path):
    done, asked = _clean_up(tmp_path, [(137, ""), (0, RESULT)])
    assert done.returncode == 0 and asked == 2
    assert "was cut off (exit 137). Trying once more." in done.stdout
    assert "ERROR" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("code", "words"),
    [(137, "memory ran out or it restarted"), (1, "the background worker did not finish it")],
)
def test_a_clean_up_cut_off_twice_says_so_with_the_code(tmp_path, code, words):
    done, asked = _clean_up(tmp_path, [(code, ""), (code, "")])
    assert done.returncode == 1 and asked == 2
    assert f"cut off twice (exit {code})" in done.stderr and words in done.stderr
    assert len(done.stderr.strip()) <= 200  # what the task's one line shows
    assert "stopped at line" not in done.stderr


def test_a_known_failure_is_told_once_and_not_tried_again(tmp_path):
    done, asked = _clean_up(tmp_path, [(1, "ERROR: the old off-site backups (x)")])
    assert done.returncode == 1 and asked == 1
    assert (done.stdout + done.stderr).count("ERROR") == 1
