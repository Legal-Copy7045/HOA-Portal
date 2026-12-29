"""Catch-up 0.179.3 (part 35), server and build scripts: open points of the
CodeRabbit sweep (#391, #398). Each script is run with stand-ins for the
system commands; nothing here touches the machine. Fictional data only."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import urllib.request
from pathlib import Path

import pytest
from django.test import override_settings

from core import update_notes
from core.tests.test_store_and_worker_hardening import _identities

ROOT = Path(__file__).resolve().parents[2]
POC = ROOT / "infra" / "poc"
CI = ROOT / ".github" / "scripts"


def _load(path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(f"part35_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run(cmd, cwd=None, **env):
    return subprocess.run(  # noqa: S603  # nosec B603
        cmd, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, timeout=60
    )


def _bin(tmp_path, **scripts) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (folder / name).write_text(f"#!/bin/bash\n{body}\n")
        (folder / name).chmod(0o755)
    return folder


# --- Release notes: the whole version, and no version passed over ----------------------------

LOG = "# Changes\n\n## [1.2.30] - 2026-01-02\n\nThirty\n\n## [1.2.3-rc.1] - 2026-01-01\n\nTry\n"


@pytest.mark.parametrize("heading", ["## [1.2.3] - 2026-01-01", "## 1.2.3 - 2026-01-01"])
def test_a_longer_version_is_not_the_one_asked_for(tmp_path, heading):
    (tmp_path / "VERSION").write_text("1.2.3\n")
    (tmp_path / "CHANGELOG.md").write_text(LOG)
    check = [sys.executable, str(CI / "check_versions.py")]
    notes = [sys.executable, str(CI / "release_notes.py"), "1.2.3"]
    assert "has no '## [1.2.3]" in _run(check, tmp_path).stdout
    assert _run(notes, tmp_path).returncode != 0
    (tmp_path / "CHANGELOG.md").write_text(f"{LOG}\n{heading}\n\nThree\n")
    assert _run(check, tmp_path).returncode == 0
    assert _run(notes, tmp_path).stdout.strip() == "Three"


def _many(agent, count, words):
    text = "- A change\n- Action needed: enter the key again\n  on its card\n\n" + "x " * words
    logs = {f"0.{n}.0": f"## 0.{n}.0 - 2026-01-01\n\n{text}\n" for n in range(1, count + 1)}
    return agent.fit(agent.releases(logs, running="0.0.0", latest=f"0.{count}.0"))


def test_no_skipped_release_is_left_out_of_the_notes():
    agent = _load(POC / "release_notes.py")
    few = _many(agent, 30, 10)
    assert len(few) == 30 and not any(r.get("short") for r in few)
    many = _many(agent, 60, 3000)
    assert len(many) == 60 and len(json.dumps(many)) <= agent.MAX_TOTAL
    assert not many[0].get("short") and many[-1]["short"]
    assert many[-1]["notes"] == "- Action needed: enter the key again on its card"


def test_even_a_very_long_list_keeps_every_version(monkeypatch):
    agent = _load(POC / "release_notes.py")
    monkeypatch.setattr(agent, "MAX_TOTAL", 7000)
    many = _many(agent, 60, 3000)
    assert len(many) == 60 and many[-1]["notes"] == ""


def test_a_release_without_a_section_is_still_listed():
    agent = _load(POC / "release_notes.py")
    got = agent.releases({"0.2.0": "# Changes\n"}, running="0.1.0", latest="0.2.0")
    assert got == [{"version": "0.2.0", "date": "", "notes": ""}]


def test_a_very_long_section_keeps_its_steps_and_says_it_is_shortened():
    agent = _load(POC / "release_notes.py")
    lines = "\n".join(f"- Fictional change {n}" for n in range(600))
    steps = "- Action needed: do both:\n  - save the key\n  - restart"
    text = f"## 1.0.1 - 2026-01-02\n\n{lines}\n{steps}\n"
    [one] = agent.releases({"1.0.1": text}, "1.0.0", "1.0.1")
    assert one["short"] and len(one["notes"]) <= agent.MAX_NOTES
    assert one["notes"].endswith(f"\n{steps}")
    assert one["notes"].startswith("- Fictional change 0\n")
    [whole] = agent.releases({"1.0.1": "## 1.0.1\n\n- A\n"}, "1.0.0", "1.0.1")
    assert whole["notes"] == "- A" and "short" not in whole


def test_the_notes_are_never_cut_inside_an_action():
    agent = _load(POC / "release_notes.py")
    action = "- Action needed: first take a copy\n  and keep it.\n  - step one\n  - step two"
    for filler in range(agent.MAX_NOTES - 120, agent.MAX_NOTES):
        got = agent.cut("- " + "x" * filler + "\n" + action + "\n- end" * 30)
        assert len(got) <= agent.MAX_NOTES
        assert agent.actions_only(got) == agent.actions_only(action), filler


@pytest.mark.parametrize(
    "text",
    [
        "- Action needed: before installing:\n\n  - step one\n\n  - step two\n\n- other",
        "Action needed: before installing:\n\n- step one\n- step two\n\n### Fixed\n\n- other",
        "- Action needed: before installing:\n  - step one\n  - step two\nPlain words\n- other",
        "Action needed: before\ninstalling:\n\n- step one\n- step two\n\n### Fixed\n\n- other",
    ],
    ids=["blank-lines", "own-list", "indented", "wrapped"],
)
def test_steps_after_a_blank_line_stay_with_their_action(text):
    agent = _load(POC / "release_notes.py")
    steps = "- Action needed: before installing:\n  - step one\n  - step two"
    got = agent.actions_only(text)
    assert got.replace(" Plain words", "") == steps
    assert "other" not in got


def test_numbered_steps_stay_and_steps_too_long_to_show_are_never_cut_unsaid():
    agent = _load(POC / "release_notes.py")
    text = "- Action needed: do both:\n\n  1. save the key\n  2. restart\n\n- other"
    steps = "- Action needed: do both:\n  1. save the key\n  2. restart"
    assert agent.actions_only(text) == steps
    many = "\n".join(f"- Action needed: fictional step {n} of a very long list" for n in range(300))
    got = agent.cut(many)
    assert len(got) <= agent.MAX_NOTES and got.endswith("\n" + agent.MORE)


@pytest.mark.parametrize(
    "text",
    [
        "- Action needed: do both:\n1. save the key\n2. restart\n- other",
        "- Action needed: do both:\n\n1. save the key\n2. restart\n\n- other",
        "Action needed: do both\n1. save the key\n2. restart\n\n- other",
        "- Action needed: do both:\n- save the key\n- restart\n\n### Fixed\n\n- other",
    ],
    ids=["directly-under", "after-a-blank-line", "no-colon", "bullets"],
)
def test_steps_that_are_not_indented_stay_with_their_action(text):
    agent = _load(POC / "release_notes.py")
    got = agent.actions_only(text)
    steps = [re.sub(r"^\s*(-|\d\.) ", "", line) for line in got.splitlines()[1:]]
    assert steps[:2] == ["save the key", "restart"]


def test_a_preview_says_when_its_notes_are_shortened():
    from core import release_preview

    agent = _load(POC / "release_notes.py")
    long = "## Unreleased\n\n" + "\n".join(f"- Change {n}" for n in range(900))
    assert agent.preview("preview/1.0.1-1", "a" * 40, long)["short"] is True
    short = agent.preview("preview/1.0.1-1", "a" * 40, "## Unreleased\n\n- One\n")
    assert short["short"] is False and short["notes"] == "- One"

    class Status:
        preview = agent.preview("preview/1.0.1-1", "a" * 40, long)

    with override_settings(DEPLOYMENT_STAGE="poc"):
        assert release_preview.available(Status()).shortened


@override_settings(APP_RELEASE="0.1.0")
def test_the_page_says_where_shortened_notes_are():
    class Status:
        latest_version = "0.3.0"
        releases_url = "https://github.com/example/portal/releases"
        release_notes = [
            {"version": "0.3.0", "date": "", "notes": "All of it"},
            {"version": "0.2.0", "date": "", "notes": "- Action needed: a", "short": True},
        ]

    found = update_notes.review(Status())
    assert [(r.version, r.short) for r in found.releases] == [("0.3.0", False), ("0.2.0", True)]
    assert found.actions == [("0.2.0", "a")]
    from django.template.loader import render_to_string

    page = render_to_string("core/system_update_review.html", {"review": found, "SHORT_NAME": "P"})
    assert page.count('data-testid="notes-short"') == 1
    assert (
        "These notes are shortened. The lines marked Action needed say what has to be done." in page
    )


# --- Nightly walk marker and the site watcher ------------------------------------------------


def test_a_failed_write_keeps_the_earlier_red_verdict(tmp_path, monkeypatch):
    walk = _load(CI / "nightly_walk.py")
    walk.mark("abc", tmp_path, "red")

    def full(self, text, **_kw):
        with open(self, "w") as out:
            out.write(text[:4])
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", full)
        with pytest.raises(OSError, match="disk full"):
            walk.mark("abc", tmp_path, "green")
    assert walk.read_marker("abc", tmp_path)[0] == "red"


@pytest.mark.parametrize(
    ("text", "verdict"), [("", "red"), ("2026", "red"), ("2026-12-01T05:00:00+00:00\n", "green")]
)
def test_an_empty_or_cut_marker_reads_as_red(tmp_path, text, verdict):
    walk = _load(CI / "nightly_walk.py")
    (tmp_path / "abc").write_text(text)
    assert walk.read_marker("abc", tmp_path)[0] == verdict


@pytest.mark.parametrize(
    ("body", "ok"), [(b"null", False), (b"[]", False), (b'"ok"', False), (b'{"status":"ok"}', True)]
)
def test_the_watcher_takes_any_other_answer_as_unhealthy(monkeypatch, body, ok):
    watcher = _load(CI / "watcher.py")

    class Answer:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, _n):
            return body

    class Opener:
        def open(self, *a, **kw):
            return Answer()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: Opener())
    assert watcher.healthy("portal.example.org") is ok


# --- Server scripts --------------------------------------------------------------------------


def test_keys_with_quotes_and_backslashes_reach_the_store_unchanged(tmp_path):
    odd = 'TEST"ONLY\\n&/secret'
    ids = _identities(
        tmp_path,
        S3_SECRET_ACCESS_KEY=odd,
        S3_ADMIN_ACCESS_KEY_ID="TESTONLYadminkey",
        S3_ADMIN_SECRET_ACCESS_KEY=odd,
    )
    assert ids["hoa-app"]["credentials"][0]["secretKey"] == odd
    assert ids["hoa-admin"]["credentials"][0]["secretKey"] == odd


def test_only_paths_that_exist_are_watched(tmp_path):
    text = (POC / "harden-host.sh").read_text()
    start = text.index("watch() {")
    block = text[start : text.index("echo", text.index("augenrules --load >", start))]
    block = block.replace("/etc/audit/rules.d/hoa-portal.rules", str(tmp_path / "rules"))
    block = block.rstrip().removesuffix("||") + "|| echo NOTLOADED"
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / ".env").write_text("")
    folder = _bin(tmp_path, augenrules="exit 1")
    script = (
        f"set -euo pipefail\nAPP_DIR='{tmp_path}/app'\nKEY_FILE='{tmp_path}/missing.key'\n"
        f"APP_HOME=\n{block}\n"
    )
    ran = _run(["bash", "-c", script], PATH=f"{folder}:{os.environ['PATH']}")
    assert ran.returncode == 0, ran.stderr
    rules = (tmp_path / "rules").read_text()
    assert f"-w {tmp_path}/app/.env -p wa -k hoa_env" in rules
    assert "missing.key" not in rules and "/etc/passwd" in rules
    assert "NOTLOADED" in ran.stdout  # said, not hidden


def test_the_backup_key_is_watched_once_it_is_made(tmp_path):
    text = (POC / "backup.sh").read_text()
    start = text.index('if [ ! -f "$KEY_FILE" ]; then')
    block = text[start : text.index('mkdir -p "$BACKUP_ROOT"', start)]
    rules = tmp_path / "rules"
    rules.write_text("# rules\n")
    folder = _bin(tmp_path, augenrules="exit 0", openssl="echo TESTONLY")
    env = {"PATH": f"{folder}:{os.environ['PATH']}", "HOA_AUDIT_RULES": str(rules)}
    script = f"set -euo pipefail\nKEY_FILE='{tmp_path}/backup.key'\n{block}"
    for _ in range(2):
        ran = _run(["bash", "-c", script], **env)
        assert ran.returncode == 0, ran.stderr
    assert rules.read_text().count("hoa_backup_key") == 1
    # Rules that could not be loaded are tried again by the next backup.
    rules.write_text("# rules\n")
    _bin(tmp_path, augenrules="exit 1", openssl="echo TESTONLY")
    ran = _run(["bash", "-c", script], **env)
    assert ran.returncode == 0 and "does not watch the backup key yet" in ran.stderr
    assert "hoa_backup_key" not in rules.read_text()
    _bin(tmp_path, augenrules="exit 0", openssl="echo TESTONLY")
    # A key put back from a recovery kit, on a server whose rules were written before.
    rules.write_text("# rules\n")
    ran = _run(["bash", "-c", script], **env)
    assert ran.returncode == 0 and "Created" not in ran.stdout
    assert rules.read_text().count("hoa_backup_key") == 1


def test_a_second_make_env_never_replaces_the_first_ones_secrets(tmp_path):
    text = (POC / "make-env.sh").read_text()
    start = text.index("umask 077")
    block = text[start : text.index('cat > "$OUTPUT"', start)]
    out = tmp_path / ".env"
    script = f'set -euo pipefail\nOUTPUT="{out}"\n{block}\necho second >"$OUTPUT"'
    assert _run(["bash", "-c", script]).returncode == 0
    assert (out.stat().st_mode & 0o777) == 0o600
    out.write_text("first")
    ran = _run(["bash", "-c", script])
    assert ran.returncode == 1 and "nothing changed" in ran.stderr
    assert out.read_text() == "first"


def _reboot(tmp_path, busy_checks: int, tries: int = 5, lock=None):
    script = tmp_path / "reboot-server.sh"
    shutil.copy(POC / "reboot-server.sh", script)
    marker, log = tmp_path / "marker", tmp_path / "log"
    marker.write_text("21 1700000000\n")
    (tmp_path / "left").write_text(str(busy_checks))
    systemctl = f"""if [ "$1" = reboot ]; then echo reboot >>"{log}"; exit 0; fi
[ "$3" = hoa-backup.service ] || exit 1
n=$(cat "{tmp_path}/left"); [ "$n" -gt 0 ] || exit 1
echo $((n - 1)) >"{tmp_path}/left"
"""
    folder = _bin(tmp_path, systemctl=systemctl, id="echo 0", pgrep="exit 1", sync="exit 0")
    ran = _run(
        ["bash", str(script), "--now"],
        PATH=f"{folder}:{os.environ['PATH']}",
        HOA_REBOOT_MARKER=str(marker),
        HOA_REBOOT_TRIES=str(tries),
        HOA_REBOOT_WAIT="0",
        HOA_REBOOT_TASK_WAIT="0",
        HOA_REBOOT_LOCK_WAIT="1",
        HOA_AGENT_LOCK=str(lock or tmp_path / "agent.lock"),
    )
    return ran, marker.exists(), log.exists()


def test_the_restart_waits_for_a_backup_that_began_meanwhile(tmp_path):
    ran, marker, restarted = _reboot(tmp_path, busy_checks=3)
    assert ran.returncode == 0, ran.stderr
    assert restarted and marker


def test_the_restart_is_given_up_when_the_backup_does_not_end(tmp_path):
    ran, marker, restarted = _reboot(tmp_path, busy_checks=99, tries=2)
    assert ran.returncode == 3 and "Not restarted" in ran.stderr
    # The agent reads it on its next run and says so on the task.
    assert not restarted and marker
    assert (tmp_path / "marker").read_text() == "21 1700000000 given-up\n"


def test_the_restart_never_cuts_off_another_server_task(tmp_path):
    import fcntl

    lock = tmp_path / "held.lock"
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        ran, marker, restarted = _reboot(tmp_path, busy_checks=0, tries=1, lock=lock)
    assert ran.returncode == 3 and "a server task" in ran.stderr
    assert marker and not restarted
