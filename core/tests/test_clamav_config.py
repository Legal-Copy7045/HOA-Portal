"""B083: the clamav container's configuration, and its health check that
reloads signatures freshclam downloaded while clamd was still loading.

Field report (v0.81.0): freshclam's first download at start finished while
clamd was still loading, its reload notice found no socket, and clamd's
SelfCheck took its baseline after the load, so clamd kept scanning with the
image's 15-day-old signatures until the next download.
"""

import os
import re
import shutil
import stat
import subprocess  # nosec B404 - runs the repository's own check script
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / "docker/clamav/clamd.conf"
CHECK = ROOT / "docker/clamav/clamd-check.sh"
COMPOSE = ROOT / "docker-compose.tunnel.yml"


def _conf() -> dict:
    out = {}
    for line in CONF.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition(" ")
            assert key not in out, f"{key} set twice"
            out[key] = value.strip()
    return out


def _clamav_service() -> str:
    text = COMPOSE.read_text()
    m = re.search(r"\n  clamav:\n(.*?)(?=\n  \S)", text, re.S)
    assert m, "clamav service missing"
    return m.group(1)


def test_clamd_conf_is_complete_and_explicit():
    conf = _conf()
    assert conf == {
        "LogFile": "/var/log/clamav/clamd.log",
        "LogTime": "yes",
        # Where freshclam writes (the clamdata volume) and clamd reads.
        "DatabaseDirectory": "/var/lib/clamav",
        "TemporaryDirectory": "/tmp",  # noqa: S108  # nosec B108 - inside the container
        # The image's entrypoint waits for this socket, and freshclam's
        # NotifyClamd (/etc/clamav/clamd.conf, this file) uses it.
        "LocalSocket": "/tmp/clamd.sock",  # noqa: S108  # nosec B108 - inside the container
        "TCPSocket": "3310",  # the portal's DOCUMENT_CLAMD_ADDRESS
        "User": "clamav",
        "Foreground": "yes",
        "SelfCheck": "600",
        "ConcurrentDatabaseReload": "no",  # D26
    }


def test_compose_mounts_conf_and_check_and_uses_the_check():
    svc = _clamav_service()
    assert "- clamdata:/var/lib/clamav" in svc
    assert "- ./docker/clamav/clamd.conf:/etc/clamav/clamd.conf:ro" in svc
    assert "- ./docker/clamav/clamd-check.sh:/opt/portal/clamd-check.sh:ro" in svc
    assert 'test: ["CMD", "sh", "/opt/portal/clamd-check.sh"]' in svc
    assert "clamdcheck.sh" not in svc  # the image's PING-only check
    # The portal reaches clamd on the TCP port the conf opens.
    assert "DOCUMENT_CLAMD_ADDRESS: clamav:3310" in COMPOSE.read_text()


# The check script, run with a fake `nc` standing in for clamd.

FAKE_NC = """#!/bin/sh
cmd="$(cat)"
echo "$cmd" >> "$NC_LOG"
case "$cmd" in
  PING) [ "$CLAMD_UP" = 1 ] && echo PONG ;;
  VERSION) echo "ClamAV 1.5.5/$LOADED/Sun Nov 22 06:27:13 2026" ;;
  RELOAD) echo RELOADING ;;
esac
exit 0
"""


def _header(version: int) -> bytes:
    head = f"ClamAV-VDB:22 Nov 2026 06-27 +0000:{version}:355844:90:x:y:z:1".encode()
    return head.ljust(512, b" ") + b"body"


@pytest.fixture
def run_check(tmp_path):
    shell = shutil.which("sh")
    if not shell:
        pytest.skip("needs a POSIX shell")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    nc = bindir / "nc"
    nc.write_text(FAKE_NC)
    nc.chmod(nc.stat().st_mode | stat.S_IEXEC)
    db = tmp_path / "db"
    db.mkdir()
    log = tmp_path / "nc.log"

    def run(*, loaded=28191, files=None, age=600, up=True):
        log.write_text("")
        for f in db.iterdir():
            f.unlink()
        for name, version in (files or {}).items():
            path = db / name
            path.write_bytes(_header(version))
            # The script reads the machine's clock, which core/tests/clock.py does
            # not put back in the day's last half hour: read the same one (#527).
            clock = subprocess.run(  # noqa: S603  # nosec B603
                [shell, "-c", "date +%s"], capture_output=True, text=True, timeout=600, check=True
            )
            stamp = int(clock.stdout) - age
            os.utime(path, (stamp, stamp))
        env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "CLAMAV_DB_DIR": str(db),
            "NC_LOG": str(log),
            "LOADED": str(loaded),
            "CLAMD_UP": "1" if up else "0",
            "CLAMD_CHECK_STATE": str(tmp_path / "clamd-check.state"),
        }
        done = subprocess.run(  # noqa: S603  # nosec B603
            [shell, str(CHECK)], env=env, capture_output=True, text=True, timeout=30
        )
        return done.returncode, done.stdout.strip(), log.read_text().split()

    return run


def test_check_fails_when_clamd_does_not_answer(run_check):
    code, out, sent = run_check(up=False, files={"daily.cld": 28204})
    assert code == 1
    assert "Unable to contact server" in out
    assert "RELOAD" not in sent


def test_check_passes_quietly_when_loaded_matches_disk(run_check):
    code, out, sent = run_check(loaded=28204, files={"daily.cld": 28204})
    assert code == 0
    assert out == "Clamd is up (daily 28204)"
    assert "RELOAD" not in sent


def test_check_reloads_a_download_clamd_missed(run_check):
    # The field case: the image's daily.cvd 28191 in memory, freshclam's
    # daily.cld 28204 on disk for ten minutes.
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204}, age=600)
    assert code == 0
    assert "28191 loaded, 28204 on disk: reload requested" in out
    assert sent.count("RELOAD") == 1


def test_check_reads_the_newest_daily_file(run_check):
    code, _, sent = run_check(loaded=28191, files={"daily.cvd": 28191, "daily.cld": 28204})
    assert code == 0
    assert "RELOAD" in sent


def test_check_leaves_a_fresh_download_to_freshclam(run_check):
    # Under 2 minutes old: freshclam's own reload notice has its turn first.
    code, _, sent = run_check(loaded=28191, files={"daily.cld": 28204}, age=10)
    assert code == 0
    assert "RELOAD" not in sent


@pytest.mark.parametrize(
    "files", [{}, {"daily.cld": 28191}, {"daily.cvd": 28100}], ids=["none", "same", "older"]
)
def test_check_never_reloads_without_a_newer_file(run_check, files):
    code, _, sent = run_check(loaded=28191, files=files)
    assert code == 0
    assert "RELOAD" not in sent


def test_check_ignores_an_unreadable_loaded_version(run_check):
    # After a failed reload clamd can report 4294967295 or nothing useful.
    code, _, sent = run_check(loaded="garbled", files={"daily.cld": 28204})
    assert code == 0
    assert "RELOAD" not in sent


def test_check_fails_after_three_reloads_that_never_take(run_check, tmp_path):
    """Release review R-4: a reload that never catches up is asked for at
    most 3 times for the same version on disk, then the check fails in plain
    words (and sends no more, since each reload pauses scanning)."""
    for n in (1, 2, 3):
        code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204})
        assert code == 0
        assert f"reload requested ({n} of 3)" in out
        assert sent.count("RELOAD") == 1
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204})
    assert code == 1
    assert out.startswith("ERROR: clamd still has daily 28191 loaded after 3 reload requests")
    assert "RELOAD" not in sent
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204})
    assert code == 1 and "RELOAD" not in sent


def test_a_newer_download_or_catching_up_starts_the_count_again(run_check, tmp_path):
    for _ in range(3):
        run_check(loaded=28191, files={"daily.cld": 28204})
    # A newer file on disk: a new version, so a new count.
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28205})
    assert code == 0 and "(1 of 3)" in out and "RELOAD" in sent
    # clamd catches up: the state is cleared.
    code, out, _ = run_check(loaded=28205, files={"daily.cld": 28205})
    assert code == 0 and out == "Clamd is up (daily 28205)"
    assert not (tmp_path / "clamd-check.state").exists()
    code, out, _ = run_check(loaded=28191, files={"daily.cld": 28206})
    assert "(1 of 3)" in out


@pytest.mark.parametrize("junk", ["", "abc def", "28204 x", "28204 3 9; rm -rf /", "\n\n"])
def test_a_garbled_state_file_counts_from_one(run_check, tmp_path, junk):
    (tmp_path / "clamd-check.state").write_text(junk)
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204})
    assert code == 0 and "(1 of 3)" in out and "RELOAD" in sent


def test_an_unwritable_state_file_still_reloads(run_check, tmp_path):
    (tmp_path / "clamd-check.state").mkdir()  # cannot be written as a file
    code, out, sent = run_check(loaded=28191, files={"daily.cld": 28204})
    assert code == 0 and "reload requested" in out and "RELOAD" in sent


# System status / health check: plain words when signatures stay old.


def test_stale_signatures_say_what_to_do(monkeypatch, settings):
    import datetime

    from django.utils import timezone

    from core import health

    settings.DOCUMENT_SCANNER = "clamd"
    now = timezone.now().replace(tzinfo=None)

    def answer(days):
        monkeypatch.setattr(
            health,
            "scanner_version",
            lambda: {
                "answering": True,
                "version": "1.5.5",
                "signatures_at": now - datetime.timedelta(days=days, hours=1),
            },
        )

    answer(15)
    ok, detail = health._signatures()
    assert not ok
    assert detail.startswith("Signatures are 15 days old")
    assert "Restart the server" in detail
    answer(1)
    assert health._signatures() == (True, "Signatures 1 day(s) old")
