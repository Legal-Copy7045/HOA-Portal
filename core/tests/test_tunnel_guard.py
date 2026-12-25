"""The tunnel connector guard (D-TUNNEL-GUARD, owner 2026-12-20: "There needs
to be a way to keep the Cloudflare tunnel up to date, and auto recover if it
fails to update").

The VM is out of reach: infra/poc/image-guard.sh runs here against a fake
docker (its container state comes from files the test writes) and a fake git
(cloudflared's release tags); the compose file, the agent and the scripts are
read; the health check and the Updates card read a stored agent report."""

from __future__ import annotations

import datetime
import re
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest
from django.utils import timezone

from core.child_env import child_env

POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
OLD = "cloudflare/cloudflared:2026.11.1@sha256:" + "a" * 64
NEW = "cloudflare/cloudflared:2026.12.0@sha256:" + "b" * 64
NEWER = "cloudflare/cloudflared:2027.1.0@sha256:" + "c" * 64
CLAM_OLD = "clamav/clamav:1.5.4@sha256:" + "d" * 64
CLAM_NEW = "clamav/clamav:1.5.5@sha256:" + "e" * 64
PG_OLD = "postgres:16.15-alpine@sha256:" + "1" * 64
PG_NEW = "postgres:16.16-alpine@sha256:" + "2" * 64
NOW = 1_800_000_000


# --- The compose file -------------------------------------------------------------------------


def test_cloudflared_has_a_health_check_that_asks_cloudflared_itself():
    from core.tests.test_image_pins import load_compose

    cf = load_compose("docker-compose.tunnel.yml")["services"]["cloudflared"]
    assert cf["healthcheck"]["test"] == ["CMD", "cloudflared", "tunnel", "ready"]
    # The readiness page on the container's own loopback only.
    assert cf["environment"]["TUNNEL_METRICS"] == "127.0.0.1:20241"
    assert "ports" not in cf and cf["read_only"] is True and cf["cap_drop"] == ["ALL"]
    # Still pinned by tag and digest, literally (Dependabot reads the line).
    assert re.fullmatch(r"cloudflare/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}", cf["image"])


# --- A fake server ----------------------------------------------------------------------------


@pytest.fixture
def vm(tmp_path):
    """A checkout with a tunnel compose file pinning NEW, a fake docker and git."""
    app = tmp_path / "app"
    app.mkdir()
    (app / "docker-compose.tunnel.yml").write_text(
        f"services:\n  cloudflared:\n    image: {NEW}\n    restart: unless-stopped\n"
        f"  clamav:\n    image: {CLAM_NEW}\n"
    )
    (app / "docker-compose.yml").write_text(f"services:\n  postgres:\n    image: {PG_NEW}\n")
    (tmp_path / "guard" / "cloudflared").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # docker: `ps -aq <service>` prints $VM/id_<service>; inspect <id> prints
    # $VM/state_<id> ("<status> <health> <started> <image>"); every call is logged.
    (bin_dir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'VM="{tmp_path}"\n'
        'echo "docker $*" >> "$VM/docker.log"\n'
        'last="${@: -1}"\n'
        'case "$*" in\n'
        '  *" ps -aq "*|*" ps -q "*) cat "$VM/id_$last" 2>/dev/null ;;\n'
        '  *"inspect -f {{.State.Status}}"*) cat "$VM/state_$last" ;;\n'
        '  *"com.docker.compose.project"*) echo oak-creek-portal ;;\n'
        '  *"inspect -f {{range"*) echo oak-creek-portal_edge ;;\n'
        "esac\n"
        "exit 0\n"
    )
    (bin_dir / "git").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "git $*" >> "{tmp_path}/git.log"\n'
        f'[ -f "{tmp_path}/tags" ] && cat "{tmp_path}/tags" || exit 128\n'
    )
    # pgrep: nothing else running unless $VM/busy exists.
    (bin_dir / "pgrep").write_text(f'#!/usr/bin/env bash\n[ -f "{tmp_path}/busy" ]\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    (tmp_path / "id_cloudflared").write_text("abc123\n")
    return tmp_path


def _state(
    vm: Path,
    status="running",
    health="healthy",
    image=NEW,
    started="2026-12-21T10:00:00Z",
    service="cloudflared",
    cid="abc123",
):
    (vm / f"id_{service}").write_text(f"{cid}\n")
    (vm / f"state_{cid}").write_text(f"{status} {health} {started} {image}\n")


def _guard(vm: Path, cmd="check", now=NOW, **env) -> subprocess.CompletedProcess:
    full = {
        "PATH": f"{vm}/bin:/usr/bin:/bin",
        "IMAGE_GUARD_TEST": "1",
        "IMAGE_GUARD_APP_DIR": str(vm / "app"),
        "IMAGE_GUARD_DIR": str(vm / "guard"),
        "IMAGE_GUARD_NOW": str(now),
        "IMAGE_GUARD_NO_LATEST": "1",
        "HOA_EGRESS_BIN": str(vm / "none"),
        **env,
    }
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(POC / "image-guard.sh"), cmd],
        capture_output=True,
        text=True,
        env=child_env(full),
        timeout=600,
    )


def _report(result, service="cloudflared") -> dict:
    line = [x for x in result.stdout.splitlines() if x.startswith(f"service={service} ")][-1]
    return dict(w.split("=", 1) for w in line.split())


def _not_held(hold: Path) -> bool:
    """No hold: no file, or a lifted one (an empty compose file kept so a
    running script's compose command that names it still works)."""
    if not hold.exists():
        return True
    body = [ln for ln in hold.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    return body == ["services: {}"]


def _log(vm: Path) -> str:
    log = vm / "docker.log"
    text = log.read_text() if log.exists() else ""
    log.unlink(missing_ok=True)
    return text


def _file(vm: Path, name: str, service="cloudflared") -> str:
    p = vm / "guard" / service / name
    return p.read_text().strip() if p.exists() else ""


# --- Healthy -----------------------------------------------------------------------------------


@needs_bash
def test_a_healthy_connector_is_remembered_as_the_last_good_version(vm):
    _state(vm)
    result = _guard(vm)
    assert result.returncode == 0, result.stderr
    r = _report(result)
    assert r["state"] == "healthy" and r["running"] == "2026.12.0" and r["pinned"] == "2026.12.0"
    assert _file(vm, "last-good") == NEW
    assert "up -d" not in _log(vm)


@needs_bash
def test_an_update_that_connects_is_noted(vm):
    (vm / "guard" / "cloudflared" / "last-good").write_text(OLD + "\n")
    _state(vm, image=NEW)
    r = _report(_guard(vm))
    assert (r["event"], r["event_a"], r["event_b"]) == ("updated", "2026.11.1", "2026.12.0")
    assert _file(vm, "last-good") == NEW


# --- A new version that does not connect ---------------------------------------------------------


@needs_bash
def test_a_new_version_that_never_connects_is_held_back_after_the_grace_time(vm):
    (vm / "guard" / "cloudflared" / "last-good").write_text(OLD + "\n")
    _state(vm, health="unhealthy", image=NEW)
    # First minute: noted, nothing done yet.
    r = _report(_guard(vm, now=NOW))
    assert r["state"] == "bad" and r["bad_since"] == str(NOW)
    assert "up -d" not in _log(vm)
    assert not (vm / "guard" / "cloudflared" / "hold.yml").exists()
    # Three minutes on: back to the last version that connected.
    result = _guard(vm, now=NOW + 180)
    r = _report(result)
    assert r["held"] == "2026.11.1" and r["event"] == "rolled-back"
    assert (r["event_a"], r["event_b"]) == ("2026.12.0", "2026.11.1")
    hold = (vm / "guard" / "cloudflared" / "hold.yml").read_text()
    assert f"services:\n  cloudflared:\n    image: {OLD}\n" in hold
    assert _file(vm, "failed") == NEW
    log = _log(vm)
    assert f"-f {vm}/guard/cloudflared/hold.yml up -d --no-deps --force-recreate cloudflared" in log


@needs_bash
def test_every_portal_script_keeps_the_hold_while_the_same_version_is_pinned(vm):
    guard = vm / "guard" / "cloudflared"
    (guard / "failed").write_text(NEW + "\n")
    _guard_hold(vm, OLD)
    out = _lib_apply(vm)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().endswith(f"-f {guard}/hold.yml")


@needs_bash
def test_a_newer_pinned_version_lifts_the_hold(vm):
    guard = vm / "guard" / "cloudflared"
    (guard / "failed").write_text(NEW + "\n")
    _guard_hold(vm, OLD)
    (vm / "app" / "docker-compose.tunnel.yml").write_text(
        f"services:\n  cloudflared:\n    image: {NEWER}\n"
    )
    out = _lib_apply(vm)
    assert "hold.yml" not in out.stdout.splitlines()[-1]
    assert "trying it" in out.stdout
    assert _not_held(guard / "hold.yml") and not (guard / "failed").exists()


@needs_bash
def test_a_lifted_hold_stays_as_an_empty_compose_file_for_running_scripts(vm):
    """SIR-501 (0.151.0 review): a script that started while the hold was on
    keeps -f hold.yml in its compose command; lifting must not delete it."""
    guard = vm / "guard" / "cloudflared"
    (guard / "failed").write_text(NEW + "\n")
    _guard_hold(vm, OLD)
    assert _lib_apply(vm).stdout.strip().endswith(f"-f {guard}/hold.yml")
    (vm / "app" / "docker-compose.tunnel.yml").write_text(
        f"services:\n  cloudflared:\n    image: {NEWER}\n"
    )
    _lib_apply(vm)
    assert (guard / "hold.yml").exists() and _not_held(guard / "hold.yml")
    again = _lib_apply(vm)
    assert again.returncode == 0 and "hold.yml" not in again.stdout.splitlines()[-1]
    assert "ignoring" not in again.stderr


@needs_bash
@pytest.mark.parametrize(
    "body",
    [
        f"services:\n  cloudflared:\n    image: {OLD}\n  web:\n    image: evil\n",
        f"services:\n  cloudflared:\n    image: {OLD}\n    privileged: true\n",
        "services:\n  cloudflared:\n    image: cloudflare/cloudflared:latest\n",
        "services:\n  cloudflared:\n    image: evil/cloudflared:2026.1.1@sha256:" + "a" * 64 + "\n",
    ],
    ids=["another-service", "extra-setting", "no-digest", "other-repository"],
)
def test_a_hold_file_of_any_other_shape_is_ignored(vm, body):
    (vm / "guard" / "cloudflared" / "failed").write_text(NEW + "\n")
    (vm / "guard" / "cloudflared" / "hold.yml").write_text(body)
    out = _lib_apply(vm)
    assert "hold.yml" not in out.stdout.splitlines()[-1]
    assert "ignoring" in out.stderr


def _guard_hold(vm: Path, ref: str):
    r = subprocess.run(  # noqa: S603  # nosec B603
        [
            BASH,
            "-c",
            'set -euo pipefail; source infra/poc/lib.sh; guard_hold_write cloudflared "$1"',
            "x",
            ref,
        ],
        capture_output=True,
        text=True,
        env=child_env({"PATH": "/usr/bin:/bin", "IMAGE_GUARD_DIR": str(vm / "guard")}),
        timeout=60,
    )
    assert r.returncode == 0, r.stderr


def _lib_apply(vm: Path) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603  # nosec B603
        [
            BASH,
            "-c",
            'set -euo pipefail; source infra/poc/lib.sh; APP_DIR="$1"; COMPOSE=(docker compose); '
            'image_holds_apply; echo "${COMPOSE[*]}"',
            "x",
            str(vm / "app"),
        ],
        capture_output=True,
        text=True,
        env=child_env({"PATH": "/usr/bin:/bin", "IMAGE_GUARD_DIR": str(vm / "guard")}),
        timeout=60,
    )


@needs_bash
def test_the_held_version_is_tried_again_after_seven_days(vm):
    guard = vm / "guard" / "cloudflared"
    (guard / "failed").write_text(NEW + "\n")
    (guard / "held-at").write_text(f"{NOW}\n")
    _guard_hold(vm, OLD)
    _state(vm, image=OLD)
    r = _report(_guard(vm, now=NOW + 6 * 86400))
    assert r["held"] == "2026.11.1" and r["state"] == "healthy"
    assert "up -d" not in _log(vm)
    r = _report(_guard(vm, now=NOW + 7 * 86400))
    assert r["state"] == "retrying" and r["held"] == "" and r["event"] == "retrying"
    log = _log(vm)
    assert "up -d --no-deps --force-recreate cloudflared" in log and "hold.yml" not in log


# --- A stuck or stopped connector --------------------------------------------------------------


@needs_bash
def test_a_stuck_connector_on_the_last_good_version_is_recreated_not_rolled_back(vm):
    (vm / "guard" / "cloudflared" / "last-good").write_text(NEW + "\n")
    _state(vm, health="unhealthy", image=NEW)
    _guard(vm, now=NOW)
    r = _report(_guard(vm, now=NOW + 200))
    assert r["event"] == "restarted" and r["held"] == ""
    assert _log(vm).count("up -d --no-deps --force-recreate cloudflared") == 1
    # Not again within ten minutes, however long it stays down.
    _guard(vm, now=NOW + 500)
    assert "up -d" not in _log(vm)
    _guard(vm, now=NOW + 200 + 600)
    assert "up -d --no-deps --force-recreate cloudflared" in _log(vm)


@needs_bash
def test_a_missing_connector_is_started(vm):
    (vm / "id_cloudflared").write_text("")
    _guard(vm, now=NOW)
    r = _report(_guard(vm, now=NOW + 180))
    assert r["state"] == "absent"
    assert "up -d --no-deps --force-recreate cloudflared" in _log(vm)


@needs_bash
def test_starting_is_given_five_minutes(vm):
    _state(vm, health="starting", started="2026-12-21T10:00:00Z")
    started = int(datetime.datetime(2026, 12, 21, 10, tzinfo=datetime.UTC).timestamp())
    assert _report(_guard(vm, now=started + 60))["state"] == "starting"
    assert _report(_guard(vm, now=started + 400))["state"] == "bad"


@needs_bash
def test_nothing_is_touched_while_an_update_runs(vm):
    (vm / "busy").write_text("")
    _state(vm, health="unhealthy")
    r = _report(_guard(vm, now=NOW + 999))
    assert r["state"] == "busy"
    assert "up -d" not in _log(vm)


@needs_bash
def test_a_container_without_a_health_check_is_left_alone(vm):
    _state(vm, health="none")
    r = _report(_guard(vm))
    assert r["state"] == "unchecked" and _file(vm, "last-good") == ""


# --- ClamAV goes back too; Postgres and the file store are only watched -----------------------


@needs_bash
def test_clamav_that_never_gets_healthy_goes_back_after_thirty_minutes(vm):
    guard = vm / "guard" / "clamav"
    guard.mkdir()
    (guard / "last-good").write_text(CLAM_OLD + "\n")
    _state(vm, health="unhealthy", image=CLAM_NEW, service="clamav", cid="c1a3a0")
    _guard(vm, now=NOW)
    r = _report(_guard(vm, now=NOW + 1700), "clamav")
    assert r["held"] == "" and "force-recreate clamav" not in _log(vm)
    r = _report(_guard(vm, now=NOW + 1800), "clamav")
    assert (r["event"], r["event_a"], r["event_b"], r["held"]) == (
        "rolled-back",
        "1.5.5",
        "1.5.4",
        "1.5.4",
    )
    assert f"-f {vm}/guard/clamav/hold.yml up -d --no-deps --force-recreate clamav" in _log(vm)
    # Both holds go on every compose command, each in its own file.
    assert "services:\n  clamav:\n    image: " + CLAM_OLD in (guard / "hold.yml").read_text()


@needs_bash
def test_a_postgres_update_is_noted_and_never_rolled_back(vm):
    guard = vm / "guard" / "postgres"
    guard.mkdir()
    (guard / "last-good").write_text(PG_OLD + "\n")
    _state(vm, image=PG_NEW, service="postgres", cid="0a0a01")
    r = _report(_guard(vm), "postgres")
    assert (r["event"], r["event_a"], r["event_b"]) == ("updated", "16.15-alpine", "16.16-alpine")
    (guard / "last-good").write_text(PG_OLD + "\n")
    _state(vm, health="unhealthy", image=PG_NEW, service="postgres", cid="0a0a01")
    _guard(vm, now=NOW)
    r = _report(_guard(vm, now=NOW + 86400), "postgres")
    assert r["state"] == "bad" and r["held"] == ""
    assert "force-recreate postgres" not in _log(vm)
    assert _not_held(guard / "hold.yml")


@needs_bash
def test_the_file_store_without_a_health_check_counts_as_working_while_it_runs(vm):
    (vm / "app" / "docker-compose.yml").write_text(
        "services:\n  seaweedfs:\n    image: chrislusf/seaweedfs:4.57@sha256:" + "3" * 64 + "\n"
    )
    _state(
        vm,
        health="none",
        image="chrislusf/seaweedfs:4.57@sha256:" + "3" * 64,
        service="seaweedfs",
        cid="5ea0ee",
    )
    assert _report(_guard(vm), "seaweedfs")["state"] == "healthy"


@needs_bash
def test_a_hold_for_one_service_never_names_another(vm):
    guard = vm / "guard" / "clamav"
    guard.mkdir()
    (guard / "failed").write_text(CLAM_NEW + "\n")
    (guard / "hold.yml").write_text(f"services:\n  cloudflared:\n    image: {OLD}\n")
    out = _lib_apply(vm)
    assert "hold.yml" not in out.stdout.splitlines()[-1] and "ignoring" in out.stderr


@needs_bash
def test_a_connector_that_was_never_started_is_not_blamed(vm):
    """SIR-002: compose created the new cloudflared but web never got healthy."""
    (vm / "guard" / "cloudflared" / "last-good").write_text(OLD + "\n")
    _state(vm, status="created", health="none", image=NEW)
    result = _guard(vm, "verify", IMAGE_GUARD_VERIFY="0", IMAGE_GUARD_POLL="0")
    assert "going back" not in result.stdout
    assert _not_held(vm / "guard" / "cloudflared" / "hold.yml")
    _guard(vm, now=NOW)
    r = _report(_guard(vm, now=NOW + 200))
    assert r["held"] == "" and r["event"] == "restarted"


@needs_bash
def test_a_long_outage_keeps_its_start_time_through_restarts(vm):
    """SIR-003/504: a restart does not make the outage look new."""
    (vm / "guard" / "cloudflared" / "last-good").write_text(NEW + "\n")
    _state(vm, health="unhealthy", image=NEW)
    _guard(vm, now=NOW)
    _guard(vm, now=NOW + 200)  # restarted
    _state(vm, health="starting", image=NEW, started="2027-01-15T08:03:20Z")
    r = _report(_guard(vm, now=NOW + 260))
    assert r["state"] == "starting" and r["bad_since"] == str(NOW)
    _state(vm, image=NEW)
    r = _report(_guard(vm, now=NOW + 320))
    assert r["state"] == "healthy" and r["bad_since"] == ""


# --- verify, right after an update ------------------------------------------------------------


@needs_bash
def test_verify_holds_a_failing_new_version_back_at_once(vm):
    (vm / "guard" / "cloudflared" / "last-good").write_text(OLD + "\n")
    _state(vm, health="unhealthy", image=NEW)
    result = _guard(vm, "verify", IMAGE_GUARD_VERIFY="0", IMAGE_GUARD_POLL="0")
    assert result.returncode == 0, result.stderr
    assert "going back to 2026.11.1" in result.stdout
    assert tuple((vm / "guard" / "cloudflared" / "hold.yml").read_text().splitlines()[-1:]) == (
        f"    image: {OLD}",
    )


@needs_bash
def test_verify_records_a_connected_update(vm):
    (vm / "guard" / "cloudflared" / "last-good").write_text(OLD + "\n")
    _state(vm)
    result = _guard(vm, "verify")
    assert "The tunnel is connected (cloudflared 2026.12.0)" in result.stdout
    assert _file(vm, "last-good") == NEW and _file(vm, "event").startswith("updated ")


@needs_bash
def test_verify_without_anything_older_only_warns(vm):
    _state(vm, health="unhealthy")
    result = _guard(vm, "verify", IMAGE_GUARD_VERIFY="0", IMAGE_GUARD_POLL="0")
    assert result.returncode == 0 and "not connected yet" in result.stderr
    assert _not_held(vm / "guard" / "cloudflared" / "hold.yml")


# --- The newest release from GitHub -------------------------------------------------------------


@needs_bash
def test_the_newest_release_is_looked_up_once_a_day(vm):
    _state(vm)
    (vm / "tags").write_text(
        "1111\trefs/tags/2026.9.1\n2222\trefs/tags/2026.12.0\n3333\trefs/tags/2026.10.2\n"
        "4444\trefs/tags/v-not-a-release\n5555\trefs/tags/2027.1.0;rm\n"
    )
    r = _report(_guard(vm, IMAGE_GUARD_NO_LATEST=""))
    assert r["latest"] == "2026.12.0" and r["latest_at"] == str(NOW)
    (vm / "git.log").unlink()
    _guard(vm, now=NOW + 3600, IMAGE_GUARD_NO_LATEST="")
    assert not (vm / "git.log").exists()
    _guard(vm, now=NOW + 86400, IMAGE_GUARD_NO_LATEST="")
    assert (
        "ls-remote --tags --refs https://github.com/cloudflare/cloudflared.git"
        in (vm / "git.log").read_text()
    )


@needs_bash
def test_github_unreachable_leaves_the_report_working(vm):
    _state(vm)
    result = _guard(vm, IMAGE_GUARD_NO_LATEST="")
    assert result.returncode == 0 and _report(result)["latest"] == ""


# --- The scripts ---------------------------------------------------------------------------------


def test_every_script_that_runs_compose_keeps_the_hold():
    """A held-back cloudflared must not come back through any portal script."""
    for script in sorted(POC.glob("*.sh")):
        text = script.read_text()
        # harden-host.sh's COMPOSE lines are in the scripts it writes (host
        # alerts), which only run `exec web` and have no lib.sh.
        if "lib.sh" not in text or script.name in ("image-guard.sh", "harden-host.sh"):
            continue
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.strip().startswith("COMPOSE=(docker compose --project-directory"):
                assert lines[i + 1].strip().startswith("image_holds_apply"), (script.name, i)


def test_start_portal_checks_the_tunnel_before_cleaning_up_images():
    start = (POC / "start-portal.sh").read_text()
    assert 'image-guard.sh" verify' in start
    assert start.index('image-guard.sh" verify') < start.index("free-disk.sh")
    assert start.index("--wait --wait-timeout 300") < start.index('image-guard.sh" verify')


def test_free_disk_keeps_the_version_to_go_back_to():
    text = (POC / "free-disk.sh").read_text()
    assert '"$GUARD_DIR"/*/last-good "$GUARD_DIR"/*/hold.yml' in text
    assert "PINS+=(" in text


def test_the_agent_runs_the_guard_before_it_needs_the_database():
    agent = (POC / "portal-agent.sh").read_text()
    guard = agent.index('image-guard.sh" check')
    assert agent.index("flock -n 9") < guard < agent.index("pg_isready")
    # Stored through psql variables, each value reduced to safe characters.
    assert "guard_value state 'a-z'" in agent
    assert "'guard_at', :'now'" in agent
    assert 'guard_repo "$svc" >/dev/null 2>&1 || continue' in agent


@needs_bash
@pytest.mark.parametrize(
    ("key", "chars", "expected"),
    [
        ("state", "a-z", "healthy"),
        ("running", "0-9.", "2026.12.0"),
        ("event", "a-z-", "rolled-back"),
        ("latest", "0-9.", "2027.1.0"),
        ("held", "0-9.", ""),
        ("missing", "a-z", ""),
    ],
)
def test_report_values_reach_sql_reduced_to_safe_characters(key, chars, expected):
    line = (
        "state=healthy running=2026.12.0'; held= event=rolled-back "
        "latest=2027.1.0$(touch\u00a0pwned) *"
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", 'source infra/poc/lib.sh; guard_value "$1" "$2"', "x", key, chars],
        input=line,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.stdout == expected
    assert not Path("pwned").exists()


def test_no_page_names_the_script():
    """D117: the card and the check speak of the app, never a script."""
    from core import tunnel_status

    text = Path("templates/core/ops/_status_tunnel.html").read_text()
    assert ".sh" not in text and "sudo" not in text
    source = Path(tunnel_status.__file__).read_text()
    messages = re.findall(r'f?"([^"]*)"', source.split("def problem", 1)[1])
    assert not [m for m in messages if ".sh" in m or "sudo" in m]


# --- The health check and the card --------------------------------------------------------------


def _report_row(**guard):
    from core.models import UpdateStatus

    now = int(timezone.now().timestamp())
    at = guard.pop("guard_at", str(now))
    g = {"state": "healthy", "running": "2026.12.0", "pinned": "2026.12.0", "latest": "2026.12.0"}
    g.update(guard)
    states = {"run_at": str(now), "guard_at": at, "guard_cloudflared": g}
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"host_security": states, "agent_seen_at": timezone.now()}
    )


@pytest.mark.django_db
def test_the_check_is_registered_and_passes_when_connected_and_current():
    from core import health

    assert "tunnel_software" in [k for k, _l, _f in health.CHECKS]
    _report_row()
    ok, detail = health._tunnel_software()
    assert ok and detail == "cloudflared 2026.12.0, connected; newest 2026.12.0"


@pytest.mark.django_db
def test_no_report_means_not_applicable():
    from core import health
    from core.models import UpdateStatus

    assert health._tunnel_software() is None
    UpdateStatus.objects.create(
        pk=1, host_security={"falco": "active"}, agent_seen_at=timezone.now()
    )
    assert health._tunnel_software() is None


@pytest.mark.django_db
def test_a_held_back_version_fails_and_says_when_it_is_tried_again():
    from core import health

    held_at = int(timezone.now().timestamp())
    _report_row(running="2026.11.1", held="2026.11.1", held_at=str(held_at))
    ok, detail = health._tunnel_software()
    assert not ok
    assert "2026.12.0 did not connect" in detail and "went back to 2026.11.1" in detail
    retry = timezone.localtime(timezone.now() + datetime.timedelta(days=7))
    assert f"on {retry:%b} {retry.day}" in detail


@pytest.mark.django_db
def test_down_for_five_minutes_fails_and_a_short_blip_does_not():
    from core import health

    now = int(timezone.now().timestamp())
    _report_row(state="bad", bad_since=str(now - 120))
    assert health._tunnel_software() == (True, "The tunnel connector is reconnecting")
    _report_row(state="bad", bad_since=str(now - 360))
    ok, detail = health._tunnel_software()
    assert not ok and "not been connected for 6 minutes" in detail


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("running", "latest", "ok"),
    [
        ("2026.4.0", "2026.12.0", True),
        ("2026.3.0", "2026.12.0", False),
        ("2025.12.1", "2027.1.0", False),
    ],
)
def test_nine_months_behind_the_newest_fails(running, latest, ok):
    from core import health

    _report_row(running=running, pinned=running, latest=latest)
    result = health._tunnel_software()
    assert result[0] is ok
    if not ok:
        assert "Cloudflare stops supporting" in result[1]
        # Nothing newer to install yet: the release itself needs a newer one (#419 SIR-507).
        assert "Updates and restarts" not in result[1] and "maintains the portal" in result[1]
        from core.models import UpdateStatus

        UpdateStatus.objects.filter(pk=1).update(behind=1)
        assert "Install the newest portal release" in health._tunnel_software()[1]
        _report_row(running=running, pinned=latest, latest=latest)
        assert "installed but not running: restart" in health._tunnel_software()[1]


@pytest.mark.django_db
def test_down_counts_while_starting_after_a_restart():
    from core import health, tunnel_status

    now = int(timezone.now().timestamp())
    _report_row(state="starting", bad_since=str(now - 20 * 60))
    ok, detail = health._tunnel_software()
    assert not ok and "not been connected for 20 minutes" in detail
    assert tunnel_status.pill(tunnel_status.summary()) == "Not connected"


@pytest.mark.django_db
def test_the_pill_follows_the_problem_order():
    """SIR-005/509: the word beside the text never contradicts it."""
    from core import tunnel_status

    now = int(timezone.now().timestamp())
    _report_row(held="2026.11.1", held_at=str(now), state="bad", bad_since=str(now - 600))
    info = tunnel_status.summary()
    assert tunnel_status.pill(info) == "Not connected"
    assert "not been connected" in tunnel_status.problem(info)


@pytest.mark.django_db
def test_a_stale_report_fails():
    from core import health

    old = int(timezone.now().timestamp()) - 30 * 60
    _report_row(guard_at=str(old))
    ok, detail = health._tunnel_software()
    assert not ok and "has not reported the tunnel connector" in detail


@pytest.mark.django_db
def test_strange_values_never_reach_the_page():
    from core import tunnel_status

    _report_row(running="<b>1</b>", event="<script>", event_a="x", state="evil")
    info = tunnel_status.summary()
    assert info["running"] == "" and info["event"] == "" and info["state"] == "unknown"


@pytest.mark.django_db
def test_a_failing_check_opens_the_tunnel_card_on_updates():
    from core import sysadmin
    from core.dashboard import CHECK_ACTIONS, CHECK_IMPACT

    assert CHECK_ACTIONS["tunnel_software"][1:] == ("area:updates", "#tunnel-connector")
    assert CHECK_IMPACT["tunnel_software"]
    href = sysadmin.check_href({"anchor": "tunnel-connector"})
    assert href.endswith("/ops/area/updates/#tunnel-connector")


@pytest.mark.django_db
def test_the_updates_page_shows_the_tunnel_card(client):
    from community.models import Role
    from community.tests.factories import make_member

    _report_row(
        event="rolled-back",
        event_a="2026.12.0",
        event_b="2026.11.1",
        event_at=str(int(timezone.now().timestamp())),
        held="2026.11.1",
        held_at=str(int(timezone.now().timestamp())),
        running="2026.11.1",
    )
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get("/ops/area/updates/").content.decode()
    card = page.split('id="tunnel-connector"', 1)[1].split("</section>", 1)[0]
    assert "Held back" in card
    assert (
        "cloudflared 2026.11.1" in card
        and "2026.12.0 did not connect; went back to 2026.11.1" in card
    )
    assert "Newest from Cloudflare" in card


@pytest.mark.django_db
def test_the_board_does_not_see_the_tunnel_card(client):
    from community.tests.factories import LotFactory, make_member

    _report_row()
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    page = client.get("/ops/area/updates/").content.decode()
    assert 'id="tunnel-connector"' not in page
