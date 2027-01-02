"""The server scripts leave a working portal when a step fails (CodeRabbit sweep,
infra-ci-1 and infra-ci-2). Each test runs the repository's own script, or the
lines of it under test, against fake docker commands; nothing here reaches a
real server."""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest

from core.tests.script_env import script_env

POC = Path("infra/poc")
BASH = shutil.which("bash")
GIT = shutil.which("git")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
needs_git = pytest.mark.skipif(GIT is None or BASH is None, reason="git or bash not installed")


def _text(name: str) -> str:
    return (POC / name).read_text()


def _bash(script: str, **env):
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", f"set -euo pipefail\nsource {POC}/lib.sh\n{script}"],
        capture_output=True,
        text=True,
        env=script_env({"PATH": "/usr/bin:/bin", **env}),
        check=False,
    )


def _run(path: Path, *args, stdin: str = "", **env):
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(path), *args],
        capture_output=True,
        text=True,
        input=stdin,
        env=script_env(env),
        check=False,
    )


def _program(folder: Path, name: str, body: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
    (folder / name).chmod(0o755)


def _app(tmp_path: Path, *names: str, env: str) -> Path:
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    for name in ("lib.sh", *names):
        shutil.copy(POC / name, poc / name)
    (tmp_path / ".env").write_text(env)
    _program(tmp_path / "bin", "id", "echo 0")
    return poc


# --- .env -----------------------------------------------------------------------------


@needs_bash
@pytest.mark.parametrize(
    "line", ["CREDENTIALS_KEK = kept", "export CREDENTIALS_KEK=kept", "  CREDENTIALS_KEK=kept"]
)
def test_a_secret_written_another_way_is_never_replaced(tmp_path, line):
    """docker compose reads these forms; a new line under one would win and lock
    away every saved key."""
    env = tmp_path / ".env"
    env.write_text(f"A=1\n{line}\n")
    done = _bash(f"env_ensure_secret {env} CREDENTIALS_KEK 32")
    assert done.returncode == 1 and "with no spaces" in done.stderr
    assert "kept" not in done.stderr
    assert env.read_text() == f"A=1\n{line}\n"
    assert _bash(f"env_add_missing {env} CREDENTIALS_KEK other").returncode == 0
    assert env.read_text() == f"A=1\n{line}\n"


@needs_bash
def test_a_comment_or_a_longer_name_does_not_count_as_the_secret(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# CREDENTIALS_KEK = example\nOLD_CREDENTIALS_KEK = x\n")
    assert _bash(f"env_ensure_secret {env} CREDENTIALS_KEK 32").returncode == 0
    assert "\nCREDENTIALS_KEK=" in env.read_text()


@needs_bash
@pytest.mark.parametrize(
    "call", ["env_update {env} A 2 B 3", "env_restore_keys {env} {env}.old A B"]
)
def test_settings_that_cannot_be_written_whole_stay_as_they_were(tmp_path, call):
    """A full disk (here /dev/full), also where a caller's `if !` turns set -e off."""
    env = tmp_path / ".env"
    env.write_text("A=1\nC=9\n")
    (tmp_path / ".env.old").write_text("A=0\nB=0\n")
    link = tmp_path / "full"
    done = _bash(
        f"mktemp() {{ ln -s /dev/full {link}; echo {link}; }}\nchmod() {{ :; }}\nchown() {{ :; }}\n"
        f"if ! {call.format(env=env)}; then echo refused; fi"
    )
    assert "refused" in done.stdout and "unchanged" in done.stderr
    assert env.read_text() == "A=1\nC=9\n" and not env.is_symlink() and not link.is_symlink()


# --- Services -------------------------------------------------------------------------

PS = "dc() { printf '%s\\n' \"$PS_OUT\"; }; COMPOSE=(dc)\n"


@needs_bash
@pytest.mark.parametrize(
    ("out", "missing"),
    [
        ("postgres|running|healthy\nweb|running|healthy\nworker|running|", ""),
        ("postgres|running|healthy\nweb|running|healthy\nworker|exited|", "worker"),
        ("postgres|running|healthy\nweb|running|starting\nworker|restarting|", "web worker"),
        ("", "postgres web worker"),
        # An off-site step's own container is not the worker (D-OFFSITE-OWN-MEMORY).
        pytest.param(
            "postgres|running||p-postgres-1\nweb|running||p-web-1\nworker|exited||p-worker-1\n"
            "worker|running||p-worker-run-0a1b2c",
            "worker",
            id="a-one-off-container-is-not-the-worker",
        ),
    ],
)
def test_services_that_are_not_running_are_named(out, missing):
    done = _bash(PS + "services_not_ready postgres web worker", PS_OUT=out)
    assert done.returncode == 0 and done.stdout == missing


@needs_bash
@pytest.mark.parametrize(("worker", "code"), [("worker|running|", 0), ("worker|exited|", 14)])
def test_a_start_whose_worker_stays_down_is_a_failure(worker, code):
    text = _text("start-portal.sh")
    tail = text[text.index('wait_services_ready "${START') :]
    out = f"postgres|running|healthy\nweb|running|healthy\nclamav|running|starting\n{worker}"
    done = _bash(PS + tail, PS_OUT=out, START_READY_SECONDS="0", WORKER_SETTLE_SECONDS="0")
    assert done.returncode == code
    assert ("not running: worker" in done.stderr) is (code == 14)


def test_an_update_whose_service_is_down_is_not_reported_installed():
    text = _text("update-portal.sh")
    check = text.index("stop 14 service-down")
    assert text.index("|| START_RC=$?") < text.index("REASON: not-running-new") < check
    assert check < text.index('echo "REASON: installed"')
    # Looked at once more first: slow to start is not down (0.169 review SIR-507).
    assert text.index('DOWN="$(portal_services_down)"\n[ -z "$DOWN" ] || stop 14') < check
    # Nor "nothing to do" the next time.
    assert 'if running_is_current HEAD && [ -z "$DOWN" ]; then' in text
    # A worker caught between two crashes is not running: every place that calls
    # an update installed uses the check that looks twice.
    assert "services_not_ready" not in text
    # The agent's "it is current now" clean-up waits for the services as well.
    agent = _text("portal-agent.sh")
    clear = agent[agent.index("clear_failed_when_current() {") :]
    assert clear.index("portal_services_down") < clear.index("UPDATE core_updatestatus")


@needs_bash
def test_the_reasons_of_the_new_stops_read_in_plain_words():
    for call, words in (
        ("14 service-down", "did not start"),
        ("15 release-gone", "no longer on GitHub"),
    ):
        done = _bash(f'update_reason_message {call} "v1.0.0" "v1.1.0"')
        assert words in done.stdout and ".sh" not in done.stdout


# --- The release that was checked is the one installed ----------------------------------


def _git(repo: Path, *args) -> str:
    return subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def releases(tmp_path):
    """main with v1.0.0 and the newer v1.1.0; v9.0.0 on another branch only."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    commits = {}
    for tag in ("v1.0.0", "v1.1.0"):
        _git(repo, "commit", "-q", "--allow-empty", "-m", tag)
        _git(repo, "tag", tag)
        commits[tag] = _git(repo, "rev-parse", "HEAD")
    bare = tmp_path / "github.git"
    _git(repo, "init", "-q", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "--tags", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "side")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "side")
    _git(repo, "tag", "v9.0.0")
    commits["v9.0.0"] = _git(repo, "rev-parse", "HEAD")
    return repo, commits


def _pick(repo, commit, seen="/nowhere/release-tags"):
    text = _text("update-portal.sh")
    start = text.index('  TAG="$(g tag --merged "origin/main"')
    end = text.index("  # Aikido #31: a release tag this machine saw")
    return _bash(
        f'g() {{ git -C {repo} "$@"; }}\n'
        'stop() { echo "REASON: $2"; exit "$1"; }\n'
        f"TAG_SEEN_FILE={seen}\nRELEASE_COMMIT={commit}\n{text[start:end]}\necho target $TARGET"
    )


@needs_git
def test_a_release_tagged_after_the_check_is_not_installed_in_its_place(releases):
    repo, commits = releases
    assert "target v1.1.0" in _pick(repo, "").stdout
    assert "target v1.0.0" in _pick(repo, commits["v1.0.0"]).stdout
    assert "target v1.1.0" in _pick(repo, commits["v1.1.0"]).stdout
    refused = _pick(repo, commits["v9.0.0"])
    assert refused.returncode == 15 and "REASON: release-gone" in refused.stdout


@needs_bash
def test_the_agent_passes_on_the_release_it_checked():
    text = _text("portal-agent.sh")
    start = text.index("  UPDATE_ARGS=()\n")
    end = text.index("  # Every path below sets RESULT", start)
    sha = "ab" * 20
    done = _bash(
        f"TRACK=main; BRANCH=main\nupdate_target() {{ echo v1.0.0; }}\ng() {{ echo {sha}; }}\n"
        f'{text[start:end]}\necho "${{UPDATE_ARGS[*]}}"'
    )
    assert done.stdout.strip() == f"--release-commit {sha}", done.stderr
    done = _bash(
        "TRACK=side; BRANCH=side\nupdate_target() { echo x; }\ng() { echo x; }\n"
        f'{text[start:end]}\necho "${{UPDATE_ARGS[*]}}"'
    )
    assert done.stdout.strip() == "--ref side", done.stderr


@needs_bash
@pytest.mark.parametrize(
    "args", [("--release-commit", "abc"), ("--ref", "main", "--release-commit", "a" * 40)]
)
def test_the_release_option_takes_one_full_commit_alone(args):
    done = _run(POC / "update-portal.sh", *args, PATH="/usr/bin:/bin")
    assert done.returncode == 2 and "full commit" in done.stderr


@needs_git
def test_a_long_list_of_changes_never_stops_the_agent(tmp_path):
    """`git log | head -20` died of SIGPIPE under pipefail once the list was long."""
    line = next(x for x in _text("portal-agent.sh").splitlines() if x.startswith('  changes="$('))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "first")
    base = _git(repo, "rev-parse", "HEAD")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    stream = "".join(
        f"commit refs/heads/main\ncommitter T <t@example.com> {i} +0000\n"
        f"data 140\n{('change ' + str(i)).ljust(140, '.')}\nM 040000 {tree} \n\n"
        for i in range(1, 3000)
    ).replace("commit refs/heads/main\n", "commit refs/heads/main\n", 1)
    stream = stream.replace("M 040000", f"from {base}\nM 040000", 1)
    subprocess.run(  # noqa: S603  # nosec B603
        [GIT, "-C", str(repo), "fast-import", "--quiet"], input=stream, text=True, check=True
    )
    done = _bash(
        f'g() {{ git -C {repo} "$@"; }}\nRUN_BASE={base}; TARGET=main\n{line.strip()}\n'
        'echo "$changes" | wc -l'
    )
    assert done.returncode == 0 and done.stdout.strip() == "20", done.stderr


def test_the_first_checkout_runs_code_from_a_release_on_main_only():
    text = _text("provision-vm.sh")
    fetch = text.index('fetch --quiet --tags origin main\n    NEWEST="$(')
    assert fetch < text.index("tag --merged origin/main --list 'v*'") < text.index("source <(git")


# --- Restore, secrets, off-site set-up ----------------------------------------------------


def test_a_restore_that_does_not_start_is_put_back():
    text = _text("restore-portal.sh")
    end = text.index('echo "==> Starting the portal"')
    assert text.index("start_portal ||", end) < text.index("\nSTOPPED=0", end)
    finish = text[text.index("finish() {") :]
    assert finish.index("stop web worker") < finish.index('load_backup "$BACKUP_ROOT/$SAFETY"')


DB_ENV = (
    "HOA_DB_NAME=hoa\nHOA_APP_DB_USER=app\nHOA_APP_DB_PASSWORD=test-old-app\n"
    "HOA_OWNER_DB_USER=owner\nHOA_OWNER_DB_PASSWORD=test-old-owner\n"
)


def _rotate_db(tmp_path, *, psql_fails_from: int = 99, refuses_once: str = "none"):
    poc = _app(tmp_path, "server-secrets.sh", "server_secrets.py", env=DB_ENV)
    log = tmp_path / "docker.log"
    _program(
        tmp_path / "bin",
        "docker",
        f'case " $* " in *" psql "*)\n  echo "$PGPASSWORD" >>{log}\n'
        f'  [ "$(wc -l <{log})" -lt {psql_fails_from} ] || exit 1\n'
        f'  [ "$PGPASSWORD" != {refuses_once} ] || [ "$(grep -c {refuses_once} {log})" -gt 1 ]'
        " || exit 1 ;;\nesac\nexit 0",
    )
    # The disk is full only for .env.
    _program(
        tmp_path / "bin", "mktemp", 'case "$*" in *.env.new*) exit 1 ;; esac\n/usr/bin/mktemp "$@"'
    )
    done = _run(
        poc / "server-secrets.sh",
        "rotate-db-password",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
        HOA_EGRESS_BIN=f"{tmp_path}/none",
        HOA_STATE_DIR=f"{tmp_path}/state",
    )
    return done, log.read_text().splitlines(), tmp_path / "state" / "db-passwords-not-finished"


@needs_bash
def test_database_passwords_go_back_when_the_settings_cannot_be_saved(tmp_path):
    done, used, pending = _rotate_db(tmp_path)
    assert done.returncode == 1 and "the old ones are put back" in done.stderr
    assert (tmp_path / ".env").read_text() == DB_ENV
    # Changed with the old passwords, put back with the new ones.
    assert used[:2] == ["test-old-app", "test-old-owner"] and len(used) == 4
    assert not pending.exists()


@needs_bash
def test_new_database_passwords_are_kept_when_a_role_will_not_go_back(tmp_path):
    done, used, pending = _rotate_db(tmp_path, psql_fails_from=3)
    assert done.returncode == 1 and "readable by root only" in done.stderr
    assert pending.stat().st_mode & 0o777 == 0o600
    assert used[2] in pending.read_text() and used[3] in pending.read_text()
    assert used[2] not in done.stdout + done.stderr


@needs_bash
def test_a_second_password_change_never_drops_what_the_first_one_kept(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    kept = "HOA_APP_DB_PASSWORD=test-kept-app\nHOA_OWNER_DB_PASSWORD=test-kept-owner\n"
    (state / "db-passwords-not-finished").write_text(kept)
    # No role answers to any password: nothing is changed and the file stays.
    done, used, pending = _rotate_db(tmp_path, psql_fails_from=1)
    assert done.returncode == 1 and "nothing changed" in done.stderr
    assert used == ["test-old-app", "test-kept-app"] and pending.read_text() == kept
    assert (tmp_path / ".env").read_text() == DB_ENV


@needs_bash
def test_a_second_password_change_first_puts_right_what_the_first_one_left(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "db-passwords-not-finished").write_text(
        "HOA_APP_DB_PASSWORD=test-kept-app\nHOA_OWNER_DB_PASSWORD=test-kept-owner\n"
    )
    # The owner role still has the password only the file holds.
    done, used, _ = _rotate_db(tmp_path, refuses_once="test-old-owner")
    assert used[:4] == ["test-old-app", "test-old-owner", "test-kept-owner", "test-old-app"]
    assert "putting both roles right first" in done.stdout


@needs_bash
def test_a_tunnel_that_cannot_be_recreated_gets_its_old_token_back(tmp_path):
    poc = _app(tmp_path, "server-secrets.sh", "server_secrets.py", env="TUNNEL_TOKEN=test-old\n")
    log = tmp_path / "docker.log"
    _program(
        tmp_path / "bin",
        "docker",
        f'case " $* " in *" up "*)\n  grep ^TUNNEL {tmp_path}/.env >>{log}\n'
        f'  [ "$(wc -l <{log})" -gt 1 ] || exit 1 ;;\nesac\nexit 0',
    )
    done = _run(
        poc / "server-secrets.sh",
        "replace-tunnel-token",
        stdin="testonly" * 20 + "\n",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
        HOA_EGRESS_BIN=f"{tmp_path}/none",
        HOA_STATE_DIR=f"{tmp_path}/state",
    )
    assert done.returncode == 1 and "the old one is put back" in done.stderr
    assert (tmp_path / ".env").read_text() == "TUNNEL_TOKEN=test-old\n"
    assert log.read_text().splitlines()[-1] == "TUNNEL_TOKEN=test-old"


@needs_bash
def test_the_old_settings_stay_on_the_server_when_env_cannot_be_put_back(tmp_path):
    """0.169 review SIR-504: that copy is the only place left with the token in use."""
    poc = _app(tmp_path, "server-secrets.sh", "server_secrets.py", env="TUNNEL_TOKEN=test-old\n")
    _program(tmp_path / "bin", "docker", 'case " $* " in *" up "*) exit 1 ;; esac\nexit 0')
    seen = tmp_path / "seen"
    # The disk fills up after the new token is written.
    _program(
        tmp_path / "bin",
        "mktemp",
        f'case "$*" in *.env.new*) [ ! -e {seen} ] || exit 1; : >{seen} ;; esac\n'
        '/usr/bin/mktemp "$@"',
    )
    done = _run(
        poc / "server-secrets.sh",
        "replace-tunnel-token",
        stdin="testonly" * 20 + "\n",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
        HOA_EGRESS_BIN=f"{tmp_path}/none",
        HOA_STATE_DIR=f"{tmp_path}/state",
    )
    assert done.returncode == 1 and "could NOT be written to .env" in done.stderr
    kept = Path(done.stderr.split("readable by root only, in ")[1].split()[0].rstrip("."))
    assert kept.read_text() == "TUNNEL_TOKEN=test-old\n"
    # The next run's own copy has another name (SIR-651).
    assert ".env.kept-" in kept.name and not list(tmp_path.glob(".env.before-*"))
    assert kept.stat().st_mode & 0o077 == 0
    assert "test-old" not in done.stdout + done.stderr


OFFSITE_OLD = (
    "BACKUP_S3_ENDPOINT_URL=https://old.example.com\nBACKUP_S3_BUCKET=old-bucket\n"
    "BACKUP_S3_ACCESS_KEY_ID=test-old-id\nBACKUP_S3_SECRET_ACCESS_KEY=test-old-value\n"
    "BACKUP_S3_REGION=auto\n"
)


@needs_bash
@pytest.mark.parametrize("fails", ["start", "check", "check, first set-up", "check, old too"])
def test_wrong_offsite_settings_do_not_replace_working_ones(tmp_path, fails):
    before = "S3_BUCKET=files\n" + ("" if "first" in fails else OFFSITE_OLD)
    poc = _app(tmp_path, "setup-offsite-backups.sh", env=before)
    count = tmp_path / "starts"
    (poc / "start-portal.sh").write_text(
        f"echo x >>{count}\n"
        + (f'[ "$(wc -l <{count})" -gt 1 ]\n' if fails == "start" else "exit 0\n")
    )
    # The old settings: could not write, or (any other answer) the way back.
    old = "echo Could not write to the bucket: 403 >&2; exit 1" if "old too" in fails else "exit 1"
    _program(
        tmp_path / "bin",
        "docker",
        f'case " $* " in *check_offsite_lock*) {old} ;; esac\nexit 0',
    )
    done = _run(
        poc / "setup-offsite-backups.sh",
        stdin=f"{'a' * 32}\nnew-bucket\ntest-new-id\ntest-new-value\n",
        PATH=f"{tmp_path}/bin:/usr/bin:/bin",
    )
    assert done.returncode == 1, done.stdout + done.stderr
    env = (tmp_path / ".env").read_text()
    if (
        "first" in fails or "old too" in fails
    ):  # nothing worked before: kept, and the lock rule is still to do
        assert "BACKUP_S3_BUCKET=new-bucket" in env and "NOT protected" in done.stderr
    else:
        assert env == before and "settings are back" in done.stderr
        assert len(count.read_text().split()) == 2
    assert ("nothing can be written" in done.stderr) is ("old too" in fails)
    assert "test-new-value" not in done.stdout + done.stderr
    assert not (tmp_path / ".env.before-offsite").exists()


@needs_bash
def test_the_test_email_works_with_no_provider_named(tmp_path):
    poc = _app(tmp_path, "test-email.sh", env="EMAIL_HOST=mail.example.com\nEMAIL_PORT=587\n")
    _program(tmp_path / "bin", "docker", "exit 0")
    path = f"{tmp_path}/bin:/usr/bin:/bin"
    done = _run(poc / "test-email.sh", "casey@example.com", PATH=path)
    assert done.returncode == 0, done.stderr
    assert "Mail server: mail.example.com port 587" in done.stdout
    done = _run(poc / "test-email.sh", PATH=path)
    assert done.returncode == 2 and "Give an address" in done.stderr


# --- The test box's own keys across a refresh ---------------------------------------------


def _keep_keys(tmp_path, exported: str, count: int):
    text = _text("refresh-test-copy.sh")
    start = text.index('KEPT="$("${COMPOSE[@]}"')
    end = text.index('"${COMPOSE[@]}" stop worker', start)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return _bash(
        f"dc() {{ printf %s {exported}; echo 'Kept {count} setting(s) of 1 service(s).' >&2; }}\n"
        f"COMPOSE=(dc); WORK={work}; KEYS_KEEP={tmp_path}/keys\n"
        f"{text[start:end]}",
    )


@needs_bash
def test_a_refresh_run_again_never_loses_the_keys_the_first_one_kept(tmp_path):
    kept = tmp_path / "keys"
    assert _keep_keys(tmp_path, "sealed-one", 3).returncode == 0
    assert kept.read_text() == "sealed-one" and kept.stat().st_mode & 0o777 == 0o600
    # The first refresh stopped after the load: the copy holds no keys.
    done = _keep_keys(tmp_path, "sealed-empty", 0)
    assert "using what it kept" in done.stdout and kept.read_text() == "sealed-one"
    # Keys saved in the browser since then are newer; the earlier ones stay too.
    assert _keep_keys(tmp_path, "sealed-two", 1).returncode == 0
    assert kept.read_text() == "sealed-two"
    others = [p for p in tmp_path.glob("keys.*") if p.is_file()]
    assert [p.read_text() for p in others] == ["sealed-one"]


@needs_bash
@pytest.mark.parametrize(
    ("tables", "loading", "keys", "want"),
    [
        ("f", False, 0, "EMPTIED|migrate|grants|start|restore"),  # stopped after the emptying
        ("t", True, 0, "EMPTIED|migrate|grants|start|restore"),  # stopped during the load
        ("t", False, 0, "restore"),  # stopped after the load
        ("t", False, 2, ""),  # keys saved in the browser since
        ("t", True, 2, ""),  # the emptying never began, and keys were saved since
        ("", False, 0, "refused"),  # the database cannot say
    ],
)
def test_a_refresh_run_again_puts_the_kept_keys_back_first(tmp_path, tables, loading, keys, want):
    text = _text("refresh-test-copy.sh")
    start = text.index('KEYS_KEEP="${KEYS_KEEP_FILE')
    end = text.index('echo "==> Finding the newest masked copy"')
    log = tmp_path / "log"
    log.touch()
    (tmp_path / "keys").write_text("sealed")
    if loading:
        (tmp_path / "keys.loading").touch()
    done = _bash(
        f"""psql_owner() {{ case "$*" in *to_regclass*) echo "{tables}" ;; *count*) echo {keys} ;;
  *) echo EMPTIED >>{log} ;; esac; }}
dc() {{ case "$*" in *--restore) [ "$(cat)" = sealed ]; echo restore >>{log} ;;
  *grants) echo grants >>{log} ;; *migrate) echo migrate >>{log} ;;
  start*) echo start >>{log} ;; esac; }}
COMPOSE=(dc); APP_USER=app; APP_DIR=$PWD; STOPPED=0
{text[start:end]}""",
        KEYS_KEEP_FILE=str(tmp_path / "keys"),
    )
    if want == "refused":
        assert done.returncode == 1 and "stay, sealed, on this server" in done.stderr
        want = ""
    else:
        assert done.returncode == 0, done.stderr
        assert not (tmp_path / "keys.loading").exists()
    assert log.read_text().split() == [w for w in want.split("|") if w]
    # Kept until the database holds them again, and no longer.
    assert (tmp_path / "keys").exists() is ("restore" not in want)


def test_a_refresh_exports_the_keys_with_web_stopped_and_drops_them_once_back():
    text = _text("refresh-test-copy.sh")
    order = [
        "stop web >/dev/null",
        "testcopy_credentials --export 2>&1",
        "stop worker >/dev/null",
        'touch "$LOADING"',
        '<"$APP_DIR/infra/poc/empty-database.sql"',
        'testcopy_credentials --restore <"$KEYS_KEEP"',
        "\ndrop_kept_keys\n",
        "testcopy_finish --stamp",
    ]
    places = [text.index(part, text.index('echo "==> Stopping the portal"')) for part in order]
    assert places == sorted(places)


# --- Backups, Postgres and the recheck job --------------------------------------------------


@needs_bash
def test_two_backups_in_one_minute_never_share_a_folder(tmp_path):
    text = _text("backup.sh")
    start = text.index('mkdir -p "$BACKUP_ROOT"')
    end = text.index('chmod 700 "$BACKUP_ROOT" "$DEST"')
    calls = tmp_path / "calls"
    clock = (
        f"date() {{ echo x >>{calls}; "
        f'if [ "$(wc -l <{calls})" -lt 3 ]; then echo 2027-01-05T0230Z; '
        "else echo 2027-01-05T0231Z; fi; }\n"
    )
    script = f"BACKUP_ROOT={tmp_path}/b\n{clock}{text[start:end]}\necho $STAMP"
    (tmp_path / "b" / "2027-01-05T0230Z").mkdir(parents=True)
    (tmp_path / "b" / "2027-01-05T0230Z" / "KEEP").touch()
    done = _bash(script, BACKUP_RETRY_SECONDS="0")
    assert done.stdout.splitlines()[-1] == "2027-01-05T0231Z", done.stderr
    assert os.listdir(tmp_path / "b" / "2027-01-05T0230Z") == ["KEEP"]
    stuck = script.replace("else echo 2027-01-05T0231Z", "else echo 2027-01-05T0230Z")
    done = _bash(stuck, BACKUP_RETRY_SECONDS="0")
    assert done.returncode == 1 and "nothing was written" in done.stderr


def test_postgres_is_healthy_only_once_it_answers_over_the_network():
    assert "pg_isready -h 127.0.0.1 -U postgres" in Path("docker-compose.yml").read_text()


def test_the_recheck_waits_for_a_run_whose_result_job_is_already_done():
    text = Path(".github/scripts/recheck.py").read_text()
    # A push during that wait: never the older commit's job again (0.169 review EXP-003).
    assert text.index("if newer():", text.index("five minutes after")) < text.index("/rerun")


# --- After the review -----------------------------------------------------------------------


@needs_bash
@pytest.mark.parametrize(
    ("restarts", "last", "code"), [("0 0", "running", 0), ("0 3", "running", 1), ("0", "exited", 1)]
)
def test_a_worker_that_keeps_restarting_is_not_running(tmp_path, restarts, last, code):
    """docker compose calls it running each time it is up for a moment."""
    turns = tmp_path / "turns"
    turns.write_text("\n".join(restarts.split()) + "\n")
    done = _bash(
        f"""dc() {{ case "$*" in *"-q worker") echo abc ;; *) echo "worker|{last}|" ;; esac; }}
docker() {{ head -1 {turns}; sed -i 1d {turns}; }}
COMPOSE=(dc)
worker_stays_up""",
        WORKER_SETTLE_SECONDS="0",
    )
    assert done.returncode == code, done.stderr


def test_every_way_an_update_ends_well_looks_at_the_services():
    text = _text("update-portal.sh")
    # A pinned install stops before it on a newer checkout: it installs nothing (#524).
    ahead = text.index('running_is_current HEAD && DOWN="')
    for reason in ("newer-than-release", "already-current", "docs-only"):
        end = text.index(reason, ahead)
        assert "portal_services_down" in text[end - 700 : end], reason


@needs_bash
def test_tidying_up_leaves_a_running_disaster_recovery_test_alone(tmp_path):
    poc = _app(tmp_path, "dr-test.sh", env="")
    log = tmp_path / "docker.log"
    _program(tmp_path / "bin", "docker", f'echo "$*" >>{log}')
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOA_DR_LOCK": str(tmp_path / "lock"),
        "HOA_EGRESS_BIN": f"{tmp_path}/none",
    }
    with open(tmp_path / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = _run(poc / "dr-test.sh", "--teardown", **env)
        assert done.returncode == 0 and "Left alone" in done.stdout and not log.exists()
    done = _run(poc / "dr-test.sh", "--teardown", **env)
    assert done.returncode == 0 and "down -v" in log.read_text()


def test_the_way_back_of_a_restore_survives_the_time_limit():
    text = _text("restore-portal.sh")
    finish = text[text.index("finish() {") : text.index("trap finish EXIT")]
    assert finish.index("trap '' TERM INT") < finish.index("load_backup")
    tasks = _text("host-tasks.sh")
    assert "TASK_MINUTES=30; TASK_GRACE_MINUTES=25; TASK_NEEDS_BACKUP=1" in tasks
    assert '--kill-after="$((TASK_GRACE_MINUTES * 60 + 30))s"' in tasks


@needs_bash
def test_a_restore_cut_off_by_the_time_limit_is_still_put_back(tmp_path):
    text = _text("restore-portal.sh")
    finish = text[text.index("finish() {") : text.index('echo "==> Finding the backup')]
    script = f"""set -uo pipefail
source {POC}/lib.sh
RESTORE_MARKER={tmp_path}/unfinished
STOPPED=1 SAFETY=safe BACKUP_ROOT={tmp_path} COMPOSE=(true)
load_backup() {{ sleep 2; echo loaded; }}
start_portal() {{ echo started; }}
remove_work() {{ :; }}
{finish}
sleep 60"""
    done = subprocess.run(  # noqa: S603  # nosec B603
        ["/usr/bin/timeout", "--kill-after=20s", "1s", BASH, "-c", script],
        capture_output=True,
        text=True,
        env=script_env({"PATH": "/usr/bin:/bin"}),
        check=False,
    )
    assert "loaded" in done.stdout and "Put back" in done.stdout and "started" in done.stdout


@needs_bash
@pytest.mark.parametrize(
    ("output", "said"),
    [
        ("==> Stopping the portal\nPut back: the safety backup safe.", "Put back: the safety"),
        ("==> Stopping the portal\nNOT put back: restore it by hand.", "NOT put back"),
        ("==> Stopping the portal\n==> Emptying", "may not be back"),
        ("==> Checking it decrypts", "minutes."),
    ],
)
def test_a_restore_over_its_time_says_whether_the_safety_backup_went_back(tmp_path, output, said):
    (tmp_path / "out").write_text(output + "\n")
    done = _bash(
        f"source {POC}/host-tasks.sh; TASK_MINUTES=30; TASK_GRACE_MINUTES=25; "
        f"host_task_summary restore_backup 124 {tmp_path}/out"
    )
    assert done.returncode == 0 and "longer than 30 minutes" in done.stdout, done.stderr
    assert said in done.stdout and len(done.stdout.splitlines()) == 1
    assert ("back" in done.stdout) is ("Stopping" in output)


# --- What the review of 0.169.0 left (catch-up #503, #524) --------------------------------


@needs_git
def test_a_release_taken_back_on_github_is_not_installed(releases, tmp_path):
    """A fetch keeps a tag GitHub no longer has."""
    repo, commits = releases
    for tag in ("v1.0.0", "v1.1.0"):
        _git(repo, "push", "-q", "origin", "--delete", tag)
        gone = _pick(repo, commits[tag])
        assert gone.returncode == 15 and "REASON: release-gone" in gone.stdout, tag
        # Nor offered again by the next check, which goes by the tags kept here.
        assert tag not in _git(repo, "tag", "--list").split()
    _git(repo, "tag", "v1.1.0", commits["v1.1.0"])
    # The same name on other code later is a moved tag, though it was never installed.
    seen = tmp_path / "release-tags"
    assert _pick(repo, commits["v1.1.0"], seen).returncode == 15
    assert seen.read_text().split() == ["v1.1.0", commits["v1.1.0"]]
    _git(repo, "tag", "v1.1.0", commits["v1.0.0"])
    assert "REASON: tag-moved" in _pick(repo, commits["v1.0.0"], seen).stdout
    _git(repo, "tag", "-f", "v1.1.0", commits["v1.1.0"])
    _git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere"))
    refused = _pick(repo, commits["v1.1.0"])
    assert refused.returncode == 5 and "REASON: github-unreachable" in refused.stdout


@needs_git
@pytest.mark.parametrize(
    ("said", "reason"),
    [
        ("git@ssh.github.com: Permission denied (publickey).", "key-refused"),
        ("Host key verification failed.", "github-identity"),
        ("no matching host key type found. Their offer: ssh-rsa", "github-identity"),
    ],
)
def test_an_install_github_refuses_says_so_at_once(said, reason):
    """D-CODE-KEY: trying four times can't change it, and the network is not to blame."""
    text = _text("update-portal.sh")
    key_stop = text[text.index("key_stop() {") : text.index("# Run git as the user")]
    done = _bash(
        f'source {POC}/lib.sh; stop() {{ echo "REASON: $2"; exit "$1"; }}\n'
        f"{key_stop}\nkey_stop 'could not resolve host'; "
        "key_stop 'error: cannot open .git/FETCH_HEAD: Permission denied'; echo retried; "
        f"key_stop '{said}'"
    )
    assert done.returncode == 19 and done.stdout.split("\n")[:2] == ["retried", f"REASON: {reason}"]
    assert text.count('key_stop "$') == 2  # a release and a preview


def test_a_pinned_install_never_rebuilds_a_newer_checkout():
    text = _text("update-portal.sh")
    newer = text.index("# main's tip was deployed on purpose (--ref main)")
    stop = text.index("stop 4 newer-than-release", newer)
    assert '[ -n "$RELEASE_COMMIT" ]' in text[newer:stop]
    # What it says is true: another reason when the newer code is not what runs.
    assert newer < text.index("running_is_current HEAD", newer) < stop
    assert newer < text.index("stop 4 unfinished-newer", newer) < stop
    assert stop < text.index("# Left as it is only when the portal really runs it", newer)


def test_the_worker_starts_only_once_a_restored_portal_answers():
    text = _text("restore-portal.sh")
    start = text[text.index("start_portal() {") : text.index("finish() {")]
    assert (
        start.index("start web ")
        < start.index('"healthy" ] || return 1')
        < start.index("start worker")
    )
    # After the way back there is nothing left to hold the worker for; without it the
    # database may be the half-restored one, and the worker stays stopped.
    finish = text[text.index("finish() {") : text.index("trap finish EXIT")]
    back, not_back = finish.split('echo "NOT put back', 1)
    assert "start worker" in back[back.index("if ! start_portal; then") :]
    assert "start_portal" not in not_back and "start worker" not in not_back


@needs_bash
def test_nothing_starts_the_portal_on_a_half_restored_database(tmp_path):
    """#580: its database has the sign-ins and the waiting email of the backup's time."""
    marker = tmp_path / "restore-unfinished"
    env = {"HOA_RESTORE_MARKER": str(marker)}
    assert _bash("refuse_half_restored; echo on", **env).stdout == "on\n"
    marker.write_text("2026-12-24T0100Z\n$(touch bad)")
    refused = _bash("refuse_half_restored; echo on", **env)
    assert refused.returncode == 1 and refused.stdout == ""
    assert "half restored" in refused.stderr and "--local 2026-12-24T0100Z" in refused.stderr
    assert "touch" not in refused.stderr
    # What starts web or the worker, or changes the settings they then start with, asks first.
    for name in [
        "start-portal.sh",
        "restart-portal.sh",
        "update-portal.sh",
        "restore-portal.sh",
        "host-updates.sh",
        "make-production.sh",
        "refresh-test-copy.sh",
        "reseed-demo.sh",
        "server-secrets.sh",
        "set-bounce-mailbox.sh",
        "set-portal-address.sh",
        "set-ses.sh",
        "set-smtp2go.sh",
        "set-stripe-key.sh",
        "set-usps.sh",
        "set-vendor-key.sh",
    ]:
        # lib.sh asks for the ones that only load it.
        alone = {"update-portal.sh", "restore-portal.sh", "host-updates.sh"}
        if name in alone:
            assert "half_restored" in _text(name), name
            continue
        assert '\nsource "$APP_DIR/infra/poc/lib.sh"\n' in _text(name), name
        script = tmp_path / name
        script.write_text(f"source {POC.resolve()}/lib.sh\necho on\n")
        done = _run(script, **env)
        assert done.returncode == 1 and done.stdout == "", name


@needs_bash
def test_a_marker_that_cannot_be_written_never_stops_the_way_back(tmp_path):
    marker = tmp_path / "restore-unfinished"
    env = {"HOA_RESTORE_MARKER": str(marker)}
    assert _bash("mark_half_restored 2026-12-24T0100Z", **env).returncode == 0
    assert marker.read_text() == "2026-12-24T0100Z\n"
    (tmp_path / "restore-unfinished.new").mkdir()  # no write can succeed
    text = _text("restore-portal.sh")
    line = text[text.index('    [ -z "$SAFETY" ] || half_restored') :].split("# Twice at most")[0]
    env = {"HOA_RESTORE_MARKER": str(marker)}
    for there in (True, False):
        if not there:
            marker.unlink()
        done = _bash(f"set -e\nSAFETY=2026-12-24T0100Z\n{line}\necho went on", **env)
        assert done.stdout.endswith("went on\n") and ("could not" in done.stdout) is not there
    # The first time, before anything is stopped or emptied, it refuses instead.
    main = text[text.index('echo "==> Stopping the portal"') :]
    assert main.index("nothing was changed") < main.index("STOPPED=1") < main.index("load_backup")


def test_the_marker_covers_the_whole_time_the_database_is_not_whole():
    text = _text("restore-portal.sh")
    main = text[text.index('echo "==> Stopping the portal"') :]
    assert (
        main.index('mark_half_restored "$SAFETY"')
        < main.index("stop web worker")
        < main.index('load_backup "$SRC"')
        # Whole before anyone works in it: the next restore takes a safety backup of that work.
        < main.index('rm -f "$RESTORE_MARKER"')
        < main.index("start_portal ||")
    )
    back = text[text.index("finish() {") : text.index("trap finish EXIT")]
    assert back.index('mark_half_restored "$SAFETY"') < back.index("load_backup")


def test_an_unreadable_bucket_is_not_called_a_missing_backup():
    text = _text("restore-portal.sh")
    unread = text.index("the off-site bucket could not be read")
    assert (
        unread < text.index("BACKUP_S3_*", unread) < text.index("no complete backup $STAMP in the")
    )


@needs_git
def test_an_update_to_a_release_taken_back_is_never_finished(releases, tmp_path):
    repo, commits = releases
    seen = tmp_path / "release-tags"
    seen.write_text("".join(f"{t} {commits[t]}\n" for t in ("v1.0.0", "v1.1.0")))

    def back(commit, file=seen):
        return _bash(
            f'. infra/poc/lib.sh\ng() {{ git -C {repo} "$@"; }}\nrelease_taken_back {commit} {file}'
        )

    assert back(commits["v1.1.0"]).returncode == 1
    _git(repo, "tag", "-d", "v1.1.0")
    gone = back(commits["v1.1.0"])
    assert gone.returncode == 0 and gone.stdout.strip() == "v1.1.0"
    assert back(commits["v1.0.0"]).returncode == 1
    assert back(commits["v1.1.0"], tmp_path / "none").returncode == 1
    text = _text("update-portal.sh")
    assert text.index('release_taken_back "$(g rev-parse HEAD)"') < text.index("  AHEAD=1")


@needs_bash
@pytest.mark.parametrize("tunnel", ["up", "down", "waiting"])
def test_a_file_store_move_says_when_the_tunnel_did_not_start(tunnel):
    text = _text("file-store-move.sh")
    note = {
        "up": "",
        "down": " The tunnel connector could not be started: people may not reach the site.",
        "waiting": " The tunnel connector is not connected yet: until it is, people may not "
        "reach the site.",
    }[tunnel]
    assert note in _text("restart-portal.sh")
    block = text[text.index("MOVED=") :].replace(
        'bash "$APP_DIR/infra/poc/restart-portal.sh"',
        f"echo 'Restarted; the site answers.{note}'",
    )
    # What an earlier, stopped move left in the bucket is in the last line too (SIR-503).
    moved = "verified 30 files in R2; 12 files there that the portal doesn't have, left alone."
    asked = f'web() {{ case "$*" in *file_store_move*) echo "{moved}" ;; esac; }}'
    done = _bash(f"{asked}\nCOMPOSE=(web)\nTO=r2\nTASK=1\n{block}")
    assert done.returncode == 0, done.stderr
    last = done.stdout.strip().splitlines()[-1]
    assert last.startswith("Done: files now live")
    assert last.endswith(f"{note} Unknown there: 12 files.") and len(last) <= 200
    assert ("tunnel" in last) is (tunnel != "up")
