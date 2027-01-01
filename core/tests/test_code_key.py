"""D-CODE-KEY: each server fetches the portal's code with a key of its own.

The functions of ``infra/poc/lib.sh`` run for real against a small git
repository; only ``ssh`` and ``ssh-keygen`` are stand-ins. The ``ssh`` one
behaves like GitHub: it serves the repository to a key it knows and answers
"Permission denied (publickey)" to any other."""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest

from core import code_key
from core.models import UpdateStatus
from core.tests.script_env import script_env

POC = Path(__file__).resolve().parent.parent.parent / "infra" / "poc"
BASH = shutil.which("bash") or "/bin/bash"
PUBLIC = "https://updates.oakcreekhoa.com/HOA-Portal.git"
SSH = "ssh://git@ssh.github.com:443/suspicious-goose/HOA-Portal.git"
PUB = "ssh-ed25519 " + "A" * 68

FAKE_SSH = """#!/usr/bin/env bash
# Like GitHub: known keys may read, nobody else; the address must be the one we expect.
echo "$*" >>"{log}"
if [ -e "{down}.other" ]; then echo "Host key verification failed." >&2; exit 255; fi
if [ -e "{down}" ]; then echo "ssh: connect to host: timed out" >&2; exit 255; fi
key=""
while [ $# -gt 1 ]; do [ "$1" = -i ] && key="$2"; shift; done
if ! grep -qxF -- "$(cat "$key")" "{known}" 2>/dev/null; then
  echo "git@ssh.github.com: Permission denied (publickey)." >&2; exit 255
fi
case "$1" in
  "git-upload-pack '/suspicious-goose/HOA-Portal.git'") exec git-upload-pack "{origin}" ;;
esac
echo "ERROR: Repository not found." >&2; exit 1
"""
FAKE_KEYGEN = """#!/usr/bin/env bash
args="$*"; file=""
while [ $# -gt 0 ]; do [ "$1" = -f ] && file="$2"; shift; done
case "$args" in
  *-y*) grep -q '^PRIVATE ' "$file" || exit 1
        printf 'ssh-ed25519 %s a comment\\n' "$(sed 's/^PRIVATE //' "$file")" ;;
  *) echo "PRIVATE AAAA$RANDOM$RANDOM" >"$file"; echo made >"$file.pub" ;;
esac
"""


def _git(*args: str, cwd: Path) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.org",
    }
    return subprocess.run(  # noqa: S603  # nosec B603 B607
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class Server:
    def __init__(self, root: Path):
        self.root, self.origin, self.app = root, root / "origin", root / "app"
        self.keys, self.bin = root / "code-key", root / "bin"
        self.known, self.down, self.log = root / "known", root / "down", root / "ssh.log"
        self.origin.mkdir()
        self.bin.mkdir()
        _git("init", "-q", "-b", "main", cwd=self.origin)
        (self.origin / "VERSION").write_text("1\n")
        _git("add", ".", cwd=self.origin)
        _git("commit", "-q", "-m", "one", cwd=self.origin)
        _git("clone", "-q", str(self.origin), str(self.app), cwd=root)
        _git("remote", "set-url", "origin", PUBLIC, cwd=self.app)
        for name, body in (
            (
                "ssh",
                FAKE_SSH.format(log=self.log, down=self.down, known=self.known, origin=self.origin),
            ),
            ("ssh-keygen", FAKE_KEYGEN),
        ):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)

    def run(self, script: str) -> str:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [BASH, "-c", f'set -euo pipefail; source "{POC}/lib.sh"; ME="$(id -un)"; {script}'],
            capture_output=True,
            text=True,
            env=script_env(
                {
                    "PATH": f"{self.bin}:/usr/bin:/bin",
                    "HOME": str(self.root),
                    "HOA_CODE_KEY_DIR": str(self.keys),
                    "GIT_CONFIG_GLOBAL": "/dev/null",
                }
            ),
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def refresh(self) -> str:
        return self.run(f'code_source_refresh "$ME" "{self.app}"; echo "$CODE_KEY_STATE"')

    def accept(self) -> None:
        self.known.write_text((self.keys / "key").read_text())

    @property
    def remote(self) -> str:
        return _git("remote", "get-url", "origin", cwd=self.app)


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


def test_updates_move_to_the_key_only_once_github_accepts_it(server):
    assert server.refresh() == "waiting"
    assert server.remote == PUBLIC  # updates go on as before
    first = (server.keys / "key").read_text()
    assert (server.keys / "key").stat().st_mode & 0o777 == 0o400
    assert server.refresh() == "waiting"
    assert (server.keys / "key").read_text() == first  # never made anew
    server.accept()
    assert server.refresh() == "ok"
    assert server.remote == SSH
    # A plain fetch, as update-portal.sh does it, now uses the key.
    (server.origin / "VERSION").write_text("2\n")
    _git("commit", "-qam", "two", cwd=server.origin)
    server.run(f'release_git "$ME" "{server.app}" fetch -q origin main')
    assert _git("show", "origin/main:VERSION", cwd=server.app) == "2"


def test_a_key_taken_away_stops_updates_and_adding_it_again_mends_them(server):
    server.refresh()
    server.accept()
    server.refresh()
    server.known.write_text("")
    assert server.refresh() == "refused"
    assert server.remote == SSH  # never back to the public address by itself
    server.accept()
    assert server.refresh() == "ok"


def test_no_answer_changes_nothing(server):
    server.down.write_text("")
    assert server.refresh() == "unreachable" and server.remote == PUBLIC
    server.down.unlink()
    server.accept()
    assert server.refresh() == "ok"
    server.down.write_text("")
    assert server.refresh() == "unreachable" and server.remote == SSH


def test_a_server_that_is_not_github_is_told_apart_and_never_used(server):
    server.refresh()
    server.accept()
    Path(f"{server.down}.other").write_text("")
    assert server.refresh() == "mismatch" and server.remote == PUBLIC
    assert (
        "prove that it is GitHub" in code_key.row(UpdateStatus(code_key_state="mismatch"))["words"]
    )


def test_a_check_that_changes_nothing_writes_nothing_under_etc(server):
    """The nightly check of the system's files (AIDE) reports any file touched there."""

    def stamps():
        return {
            p: (p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_ctime_ns)
            for p in (server.keys, *server.keys.iterdir())
        }

    server.refresh()
    before = stamps()
    assert {p.name for p in before} == {server.keys.name, "key", "key.pub", "known_hosts"}
    server.refresh()
    assert stamps() == before
    # GitHub's new host key, put there by hand until a release brings it.
    (server.keys / "host_key").write_text("[ssh.github.com]:443 ssh-ed25519 AAAAnew\n")
    server.refresh()
    assert (server.keys / "known_hosts").read_text().split()[2] == "AAAAnew"


def test_a_closed_key_folder_is_opened_again_for_the_checkouts_owner(server):
    """Git runs as the user who owns the checkout: a folder closed to them stops every update
    (stand-in review of 0.241.0, SIR-001)."""
    server.refresh()
    server.keys.chmod(0o700)
    server.refresh()
    assert server.keys.stat().st_mode & 0o777 == 0o755
    assert (server.keys / "key").stat().st_mode & 0o777 == 0o400
    # The hardening script, run after the key was made, leaves it open too.
    made = [
        line
        for line in (POC / "harden-host.sh").read_text().splitlines()
        if line.startswith("install -d") and "/etc/hoa-portal-code-key" in line
    ]
    assert made == ["install -d -m 0755 /etc/hoa-portal-code-key"]


def test_the_key_in_use_is_told_apart_from_a_copy_that_may_be_deleted(server, tmp_path):
    """The installer names the file it was given as one to delete, never the key itself."""
    server.refresh()
    (tmp_path / "link").symlink_to(server.keys / "key")
    (tmp_path / "copy").write_text((server.keys / "key").read_text())
    ask = "if code_key_is_ours '{}'; then echo ours; else echo copy; fi"
    said = [server.run(ask.format(p)) for p in (server.keys / "key", tmp_path / "link")]
    assert said == ["ours", "ours"]
    assert server.run(ask.format(tmp_path / "copy")) == "copy"
    install = (POC / "install.sh").read_text()
    assert '! code_key_is_ours "$CODE_KEY"; then\n    printf' in install


def test_another_key_is_tried_apart_with_the_same_host_key(server, tmp_path):
    given = tmp_path / "given"
    given.write_text("PRIVATE AAAAgiven\n")
    server.refresh()
    first = (server.keys / "key").read_text()
    assert server.run(f'code_key_works "$ME" "{given}"') == "refused"
    server.known.write_text(given.read_text())
    (server.keys / "host_key").write_text("[ssh.github.com]:443 ssh-ed25519 AAAAnew\n")
    shown = server.run(
        f'code_key_try() {{ cut -d" " -f3 "$CODE_KEY_DIR/known_hosts"; }}; '
        f'code_key_works "$ME" "{given}"'
    )
    assert shown == "AAAAnew"  # the one put there by hand counts here too
    assert server.run(f'code_key_works "$ME" "{given}"') == "ok"
    assert (server.keys / "key").read_text() == first


def test_an_address_set_by_hand_is_left_alone(server):
    _git("remote", "set-url", "origin", "https://example.org/fork.git", cwd=server.app)
    assert server.refresh() == "other"
    assert server.remote == "https://example.org/fork.git"
    assert not server.keys.exists()


def test_github_is_checked_by_its_published_key_and_no_other_setting_counts(server):
    server.refresh()
    used = server.log.read_text()
    for option in (
        "-F /dev/null",
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "IdentitiesOnly=yes",
        "GlobalKnownHostsFile=/dev/null",
        f"UserKnownHostsFile={server.keys}/known_hosts",
    ):
        assert option in used
    host, kind, key = (server.keys / "known_hosts").read_text().split()
    assert (host, kind) == ("[ssh.github.com]:443", "ssh-ed25519")
    import base64
    import hashlib

    # https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
    digest = base64.b64encode(hashlib.sha256(base64.b64decode(key)).digest()).decode()
    assert digest.rstrip("=") == "+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"


def test_only_the_public_half_leaves_the_server(server):
    server.refresh()
    public = server.run("code_key_public")
    private = (server.keys / "key").read_text().split()[1]
    assert public == f"ssh-ed25519 {private}"  # the stand-in's public half, without its comment
    agent = (POC / "portal-agent.sh").read_text()
    assert 'key="$(code_key_public || true)"' in agent
    assert "code-key/key" not in agent and "CODE_KEY_DIR" not in agent


def test_a_key_brought_along_replaces_the_servers_own(server, tmp_path):
    given = tmp_path / "given"
    given.write_text("PRIVATE AAAAgiven\n")
    server.refresh()
    server.run(f'code_key_ensure "$ME" "{given}"')
    assert server.run("code_key_public") == "ssh-ed25519 AAAAgiven"
    given.write_text("not a key\n")
    assert "refused" in server.run(f'code_key_ensure "$ME" "{given}" 2>/dev/null || echo refused')
    assert server.run("code_key_public") == "ssh-ed25519 AAAAgiven"  # the good one stays
    # A full disk while the next one is copied: the good one stays too.
    given.write_text("PRIVATE AAAAnext\n")
    cut = f'cat() {{ [ "$1" = "{given}" ] && {{ echo PRIV; return 1; }}; command cat "$@"; }}; '
    assert "refused" in server.run(f'{cut}code_key_ensure "$ME" "{given}" || echo refused')
    assert (server.keys / "key").read_text() == "PRIVATE AAAAgiven\n"
    assert server.run("code_key_public") == "ssh-ed25519 AAAAgiven"
    assert sorted(p.name for p in server.keys.iterdir()) == ["key", "key.pub", "known_hosts"]
    # Another kind of key: the Portal update card could not show its public half.
    keygen = server.bin / "ssh-keygen"
    keygen.write_text(keygen.read_text().replace("'ssh-ed25519 %s", "'ssh-rsa %s"))
    said = server.run(f'code_key_ensure "$ME" "{given}" 2>&1 || echo refused')
    assert "not an Ed25519 private key" in said and said.endswith("refused")
    assert (server.keys / "key").read_text() == "PRIVATE AAAAgiven\n"


@pytest.mark.parametrize(
    ("state", "asks"),
    [("waiting", True), ("refused", True), ("ok", False), ("unreachable", False), ("other", False)],
)
def test_the_page_asks_for_the_key_only_while_github_does_not_know_it(state, asks):
    row = code_key.row(UpdateStatus(code_key_state=state, code_key_public=PUB))
    assert bool(row["add"]) is asks


def test_nothing_is_shown_before_the_server_reported_or_for_an_odd_value():
    assert code_key.row(UpdateStatus()) is None
    assert code_key.row(UpdateStatus(code_key_state="<b>")) is None
    row = code_key.row(UpdateStatus(code_key_state="waiting", code_key_public="<script>"))
    assert row["add"] == ""
