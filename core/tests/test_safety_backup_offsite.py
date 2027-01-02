"""The safety backup before a restore, and the off-site bucket: a new server has only the
recovery kit's read-only key, and a bucket can be out of reach on the day it matters. The
part of backup.sh that copies off-site runs here with a fake docker."""

import re
import shutil
import subprocess  # nosec B404 - runs the repository's own script
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import OperationalError

from core import credentials, offsite
from core.tests.script_env import loader_env

pytestmark = pytest.mark.django_db
BACKUP = Path("infra/poc/backup.sh")
FILES = ("db.dump.enc", "files.tar.enc", "SHA256SUMS", "HMAC-SHA256")
SAFETY, NIGHTLY = 1, 0


def _copy(
    tmp_path,
    *,
    keep,
    bucket=True,
    write_key=True,
    fails="",
    no_write_key="3",
    ends="1",
    once=False,
    no_bucket="3",
):
    """Run the off-site part; (exit code, what it printed, the docker calls)."""
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not installed")
    text = BACKUP.read_text()
    part = text[text.index("copy_offsite() {") : text.index('echo "==> Removing local backups')]
    dest = tmp_path / "backup"
    dest.mkdir()
    for name in (*FILES, "KEEP") if keep else FILES:
        (dest / name).write_text("x")
    fake = tmp_path / "docker"
    fake.write_text(
        '#!/usr/bin/env bash\necho "$*" >>"$CALLS"\ncase "$*" in\n'
        '  *"offsite_configured --for-upload"*) exit "$NO_WRITE_KEY" ;;\n'
        '  *offsite_configured*) exit "$NO_BUCKET" ;;\n'
        '  *"--kind offsite"*) [ "$FAILS" != heartbeat ] || exit 1 ;;\n'
        "  *push_backup*) cat >/dev/null\n"
        '    [ -z "$FAILS" ] || [[ "$*" != *"$FAILS"* ]] || [ -e "$ONCE" ] \\\n'
        '      || { [ -z "$ONCE" ] || touch "$ONCE"; exit "$ENDS"; } ;;\n'
        "esac\n"
    )
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    calls.write_text("")
    ran = subprocess.run(  # noqa: S603  # nosec B603
        [
            bash,
            "-c",
            f"set -euo pipefail\ntrap 'echo TRAPPED' ERR\nCOMPOSE=({fake})\n"
            "WEB=(exec -T web)\nWORKER=(run --rm -T --no-deps worker)\n"
            f"STAMP=2026-12-25T0230Z\nDEST={dest}\nHERE_IS_ENOUGH={keep}\n{part}\necho WENT-ON",
        ],
        capture_output=True,
        text=True,
        env={
            **loader_env(),
            "PATH": "/usr/bin:/bin",
            "CALLS": str(calls),
            "FAILS": fails,
            "ENDS": ends,
            "OFFSITE_RETRY_SECONDS": "0",
            "ONCE": str(tmp_path / "once") if once else "",
            "NO_BUCKET": "0" if bucket else no_bucket,
            "NO_WRITE_KEY": "0" if bucket and write_key else no_write_key,
        },
        timeout=3 * 3600,
    )
    return ran.returncode, ran.stdout + ran.stderr, calls.read_text()


@pytest.mark.parametrize("fails", ["KEEP", "db.dump.enc", "HMAC-SHA256"])
def test_a_safety_backup_counts_when_the_bucket_fails(tmp_path, fails):
    code, out, calls = _copy(tmp_path, keep=SAFETY, fails=fails)
    assert code == 0 and "WENT-ON" in out and "TRAPPED" not in out
    assert "WARNING: the off-site copy failed" in out
    assert "--kind offsite" not in calls  # never counted as copied off-site


def test_a_nightly_backup_still_fails_when_the_bucket_does(tmp_path):
    code, out, calls = _copy(tmp_path, keep=NIGHTLY, fails="db.dump.enc")
    assert code == 1 and "WENT-ON" not in out
    assert "ERROR: the off-site copy failed; the copy on this server is complete." in out
    assert "files.tar.enc" not in calls and "--kind offsite" not in calls


@pytest.mark.parametrize(("ends", "why"), [("137", True), ("1", False)])
def test_a_failed_copy_names_the_file_and_an_upload_cut_off_from_outside(tmp_path, ends, why):
    # Killed at the memory limit (12-28): the upload itself printed nothing.
    code, out, _calls = _copy(tmp_path, keep=NIGHTLY, fails="files.tar.enc", ends=ends)
    line = next(x for x in out.splitlines() if x.startswith("ERROR"))
    assert code == 1 and "Not sent: files.tar.enc" in line
    assert ("memory ran out" in line) == why


@pytest.mark.parametrize("ends", ["137", "1"])
def test_an_upload_that_stops_once_is_tried_again(tmp_path, ends):
    # The test portal, 2027-01-02: the first file, a few bytes long, was cut off.
    code, out, calls = _copy(tmp_path, keep=NIGHTLY, fails="db.dump.enc", ends=ends, once=True)
    assert code == 0 and f"db.dump.enc did not go (exit {ends}). Trying once more." in out
    assert calls.count("-db.dump.enc") == 2 and calls.count("-files.tar.enc") == 1
    assert "db.dump.enc --again 1\n" in calls and calls.count("--again") == 1
    assert "--kind offsite" in calls and "ERROR" not in out and "TRAPPED" not in out


def test_an_upload_is_tried_twice_at_most(tmp_path):
    _code, out, calls = _copy(tmp_path, keep=NIGHTLY, fails="db.dump.enc", ends="137")
    assert calls.count("-db.dump.enc") == 2
    line = next(x for x in out.splitlines() if x.startswith("ERROR"))
    assert len(line) <= 200  # what the task's one line shows


@pytest.mark.parametrize("no_answer", ["1", "125", "137"])
def test_a_question_that_could_not_be_asked_is_no_missing_bucket(tmp_path, no_answer):
    # The container could not start: never a backup without an off-site copy that reads as done.
    for folder, answers in (
        ("a", {"no_write_key": no_answer}),
        ("b", {"no_bucket": no_answer}),
    ):
        (tmp_path / folder).mkdir()
        code, out, calls = _copy(
            tmp_path / folder, keep=NIGHTLY, bucket=False, fails="db.dump.enc", **answers
        )
        assert code == 1 and "push_backup" in calls
        assert "ERROR: the off-site copy failed" in out and "no off-site bucket" not in out


def test_a_second_try_takes_a_file_that_is_there_already(monkeypatch, settings, capsys):
    """Cut off after the file was stored: the bucket's lock would refuse to replace it."""
    settings.BACKUP_S3_BUCKET = "made-up-backups"
    sent = []
    monkeypatch.setattr(offsite, "push", lambda name, stream: sent.append(name) or 5)

    class Bucket:
        def head_object(self, Bucket, Key):
            if Key != "backups/S-db.dump.enc":
                raise ValueError("not there")
            return {"ContentLength": 5}

    monkeypatch.setattr(offsite, "_client", Bucket)
    call_command("push_backup", "--name", "S-db.dump.enc", "--again", "5")
    assert sent == [] and "was off-site already (5 bytes)" in capsys.readouterr().out
    call_command("push_backup", "--name", "S-db.dump.enc", "--again", "6")  # another size
    call_command("push_backup", "--name", "S-files.tar.enc", "--again", "5")  # not there
    call_command("push_backup", "--name", "S-db.dump.enc")  # a first try never asks
    assert sent == ["S-db.dump.enc", "S-files.tar.enc", "S-db.dump.enc"]


def test_no_off_site_step_runs_inside_the_worker():
    """A second program beside the worker takes it past its memory limit, and the server then
    kills the worker and the step with it (D-OFFSITE-OWN-MEMORY). Left inside: what a person runs
    by hand right after the worker restarted, and the opened test copy (Docker logs the output of
    a container of its own)."""
    steps = re.compile(
        r"exec\b[^\n]*\bworker python manage\.py (push_backup|pull_backup|offsite_configured|"
        r"prune_offsite_backups|backup_inventory|check_offsite_lock|testcopy_fetch|testcopy_seal)"
    )
    for script in sorted(BACKUP.parent.glob("*.sh")):
        left = {
            "setup-offsite-backups.sh": {"offsite_configured", "check_offsite_lock"},
            "refresh-test-copy.sh": {"testcopy_fetch"},
        }
        assert set(steps.findall(script.read_text())) <= left.get(script.name, set()), script.name
    for name in ("backup.sh", "restore-portal.sh"):  # these name the container in a variable
        own = re.search(r"^(?:IN_)?WORKER=\((.*)\)$", (BACKUP.parent / name).read_text(), re.M)
        assert own and own.group(1).endswith("run --rm -T --no-deps worker"), name


@pytest.mark.parametrize("keep", [SAFETY, NIGHTLY])
def test_nothing_is_uploaded_with_only_the_kits_read_only_key(tmp_path, keep):
    code, out, calls = _copy(tmp_path, keep=keep, write_key=False)
    assert code == 0 and "write key is not on this server" in out
    assert ("WARNING: this backup has no off-site copy" in out) == (keep == NIGHTLY)
    assert "push_backup" not in calls and "--kind offsite" not in calls


def test_the_release_before_still_running_goes_off_site_as_before(tmp_path):
    # After an update that failed: it doesn't know --for-upload and exits 2.
    code, _out, calls = _copy(tmp_path, keep=NIGHTLY, write_key=False, no_write_key="2")
    assert code == 0 and "push_backup" in calls and "--kind offsite" in calls


@pytest.mark.parametrize(("keep", "ends"), [(SAFETY, 0), (NIGHTLY, 1)])
def test_a_copy_the_portal_could_not_record_is_not_called_failed(tmp_path, keep, ends):
    code, out, calls = _copy(tmp_path, keep=keep, fails="heartbeat")
    assert code == ends and "HMAC-SHA256" in calls
    assert "the backup is off-site, but the portal could not record it" in out
    assert "copy failed" not in out


def test_a_backup_that_goes_off_site_is_recorded_and_no_bucket_is_said(tmp_path):
    code, out, calls = _copy(tmp_path, keep=SAFETY)
    assert code == 0 and "WARNING" not in out
    pushed = [c for c in calls.splitlines() if "push_backup" in c]
    assert pushed[0].endswith("-KEEP") and pushed[-1].endswith("-HMAC-SHA256")
    assert calls.splitlines()[-1].endswith("backup_heartbeat --kind offsite")
    (tmp_path / "none").mkdir()
    code, out, calls = _copy(tmp_path / "none", keep=SAFETY, bucket=False)
    assert code == 0 and "no off-site bucket set up" in out and "push_backup" not in calls


@pytest.mark.parametrize("question", [(), ("--for-upload",)])
def test_a_database_that_is_away_never_means_no_bucket(settings, monkeypatch, question):
    settings.BACKUP_S3_BUCKET = settings.BACKUP_S3_READ_BUCKET = ""

    def away():
        raise OperationalError("made-up: the database is away")

    credentials.forget()
    assert _exit_code(*question) == 3
    monkeypatch.setattr(credentials, "_load", away)
    credentials.forget()
    with pytest.raises(OperationalError):  # manage.py ends with 1, and the copy is tried
        _exit_code(*question)


def _exit_code(*args) -> int:
    try:
        call_command("offsite_configured", *args)
    except SystemExit as exc:
        return exc.code
    return 0


def test_uploads_need_the_write_key(settings):
    settings.BACKUP_S3_BUCKET = settings.BACKUP_S3_ACCESS_KEY_ID = ""
    settings.BACKUP_S3_SECRET_ACCESS_KEY = ""  # nosec B105 - not set
    settings.BACKUP_S3_READ_BUCKET = "made-up-backups"
    settings.BACKUP_S3_READ_ACCESS_KEY_ID = "made-up-read-id"
    settings.BACKUP_S3_READ_SECRET_ACCESS_KEY = "made-up-read-secret"  # nosec B105 - made up
    credentials.forget()
    assert offsite.configured() and not offsite.can_upload()
    assert _exit_code() == 0 and _exit_code("--for-upload") == 3
    settings.BACKUP_S3_ACCESS_KEY_ID = "made-up-write-id"
    assert not offsite.can_upload()
    settings.BACKUP_S3_SECRET_ACCESS_KEY = "made-up-write-secret"  # nosec B105 - made up
    assert offsite.can_upload() and _exit_code("--for-upload") == 0
