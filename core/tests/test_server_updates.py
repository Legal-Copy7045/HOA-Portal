"""The server's own software (D-UPDATES, owner 2026-12-21: "is there anything
else we should be checking for to keep updated?").

infra/poc/host-updates.sh runs here against fakes: dpkg-query, apt-cache and
apt-get read and write a small package table, docker answers from files, and
the agent's lock is a file in the test's folder. The panel and the "Server
updates" health check read a stored agent report."""

from __future__ import annotations

import datetime
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest
from django.utils import timezone

POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")
NOW = 1_800_000_000


@pytest.fixture
def host(tmp_path):
    """A server: installed versions in pkgs/<name>, candidates in cand/<name>;
    apt-get install moves installed to what it is asked for (or fails when
    $VM/apt_fails exists); docker says every container is healthy unless
    $VM/unhealthy exists (or, after an install, $VM/unhealthy_after)."""
    (tmp_path / "pkgs").mkdir()
    (tmp_path / "cand").mkdir()
    (tmp_path / "app").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    vm = str(tmp_path)
    scripts = {
        "dpkg-query": (
            f'VM="{vm}"; pkg="${{@: -1}}"\n'
            '[ -f "$VM/pkgs/$pkg" ] || exit 1\n'
            'echo "install ok installed $(cat "$VM/pkgs/$pkg")"\n'
        ),
        "dpkg": (
            # dpkg --compare-versions a gt b, numeric dotted compare
            '[ "$1" = --compare-versions ] || exit 0\n'
            '[ "$(printf "%s\\n%s\\n" "$2" "$4" | sort -V | tail -1)" = "$2" ] && [ "$2" != "$4" ]\n'  # noqa: E501
        ),
        "apt-cache": (
            f'VM="{vm}"; pkg="${{@: -1}}"\n'
            'echo "$pkg:"; echo "  Installed: x"; echo "  Candidate: $(cat "$VM/cand/$pkg" 2>/dev/null || echo "(none)")"\n'  # noqa: E501
        ),
        "apt-get": (
            f'VM="{vm}"\n'
            'echo "apt-get $*" >> "$VM/apt.log"\n'
            '[ "$1" = update ] && exit 0\n'
            '[ -f "$VM/apt_fails" ] && exit 100\n'
            'for a in "$@"; do case "$a" in -*|install) ;; *=*) echo "${a#*=}" > "$VM/pkgs/${a%%=*}" ;;\n'  # noqa: E501
            '  *) [ -f "$VM/cand/$a" ] && cp "$VM/cand/$a" "$VM/pkgs/$a" ;; esac; done\n'
            '[ -f "$VM/unhealthy_after" ] && touch "$VM/unhealthy"\n'
            '[ -f "$VM/rollback_heals" ] && case "$*" in *allow-downgrades*) rm -f "$VM/unhealthy" ;; esac\n'  # noqa: E501
            "exit 0\n"
        ),
        "docker": (
            f'VM="{vm}"\n'
            'echo "docker $*" >> "$VM/docker.log"\n'
            'case "$*" in\n'
            '  *" ps -q "*) echo abc123 ;;\n'
            '  *"inspect -f {{.State.Status}}/"*) if [ -f "$VM/unhealthy" ]; then echo running/unhealthy; else echo running/healthy; fi ;;\n'  # noqa: E501
            "  info*) exit 0 ;;\n"
            "esac\n"
            "exit 0\n"
        ),
        "systemctl": f'echo "systemctl $*" >> "{vm}/systemctl.log"\nexit 0\n',
        "systemd-run": f'echo "systemd-run $*" >> "{vm}/later.log"\nexit 0\n',
        "flock": "exit 0\n",
        # The server's own connection to Cloudflare; anything else runs as usual.
        "timeout": (
            f'case "$*" in *dev/tcp*) [ ! -f "{vm}/cloudflare_down" ] ;; '
            '*) exec /usr/bin/timeout "$@" ;; esac\n'
        ),
    }
    for name, body in scripts.items():
        p = bin_dir / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(0o755)
    return tmp_path


def _pkgs(host: Path, **versions):
    for name, v in versions.items():
        (host / "pkgs" / name.replace("_", "-")).write_text(v + "\n")


def _cands(host: Path, **versions):
    for name, v in versions.items():
        (host / "cand" / name.replace("_", "-")).write_text(v + "\n")


def _run(host: Path, cmd="run", now=NOW, env=None) -> subprocess.CompletedProcess:
    env = {
        **(env or {}),
        "PATH": f"{host}/bin:/usr/bin:/bin",
        "HOST_UPDATES_TEST": "1",
        "HOST_UPDATES_APP_DIR": str(host / "app"),
        "HOST_UPDATES_DIR": str(host / "state"),
        "HOST_UPDATES_LOCK": str(host / "lock"),
        "HOST_UPDATES_NOW": str(now),
        "HOST_UPDATES_WAIT": "0",
        "HOST_UPDATES_POLL": "0",
        "IMAGE_GUARD_DIR": str(host / "guard"),
        "HOA_EGRESS_BIN": str(host / "none"),
    }
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(POC / "host-updates.sh"), cmd],
        capture_output=True,
        text=True,
        env=env,
        timeout=600,
    )


def _state(host: Path, name: str) -> str:
    p = host / "state" / name
    return p.read_text().strip() if p.exists() else ""


DOCKER = {"docker_ce": "5:29.1.0-1", "docker_ce_cli": "5:29.1.0-1", "containerd.io": "1.7.30-1"}


@needs_bash
def test_newer_docker_is_installed_checked_and_recorded(host):
    _pkgs(host, **DOCKER, docker_compose_plugin="2.40.0-1")
    _cands(
        host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1", docker_compose_plugin="2.40.0-1"
    )
    result = _run(host)
    assert result.returncode == 0, result.stderr
    assert "Updated and checked: docker-ce docker-ce-cli" in result.stdout
    assert (host / "pkgs" / "docker-ce").read_text().strip() == "5:29.2.0-1"
    assert _state(host, "engine").split()[0::2] == ["updated", "5:29.1.0-1"]
    assert _state(host, "engine").split()[-1] == "5:29.2.0-1"
    assert _state(host, "run").startswith("updated ")
    apt = (host / "apt.log").read_text()
    assert "--only-upgrade docker-ce docker-ce-cli" in apt
    assert "docker-compose-plugin" not in apt.split("update", 1)[-1]  # already current
    # The portal was brought back and checked, tunnel included.
    assert "up -d --wait" in (host / "docker.log").read_text()


@needs_bash
def test_an_update_that_leaves_the_portal_unhealthy_is_put_back(host):
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    (host / "unhealthy_after").write_text("")
    (host / "rollback_heals").write_text("")
    result = _run(host)
    assert result.returncode == 0
    assert "putting back docker-ce=5:29.1.0-1 docker-ce-cli=5:29.1.0-1" in result.stderr
    assert (host / "pkgs" / "docker-ce").read_text().strip() == "5:29.1.0-1"
    assert _state(host, "engine").startswith("rolled-back ")
    assert _state(host, "run").startswith("rolled-back ")
    assert "systemctl restart docker" in (host / "systemctl.log").read_text()


@needs_bash
def test_a_rollback_that_does_not_heal_is_reported_as_failed(host):
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1")
    (host / "unhealthy_after").write_text("")
    result = _run(host)
    assert "needs a person" in result.stderr
    assert _state(host, "run").startswith("failed ")


@needs_bash
def test_nothing_is_touched_while_the_portal_is_unhealthy(host):
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1")
    (host / "unhealthy").write_text("")
    result = _run(host)
    assert "not healthy now; not updating" in result.stderr
    assert not (host / "apt.log").exists()
    assert _state(host, "run").startswith("skipped-unhealthy ")


@needs_bash
def test_everything_current_changes_nothing(host):
    _pkgs(host, **DOCKER)
    _cands(host, **{k.replace("_", "-"): v for k, v in DOCKER.items()})
    result = _run(host)
    assert "Everything is current." in result.stdout
    assert "install" not in (host / "apt.log").read_text()
    assert _state(host, "run").startswith("current ")


@needs_bash
def test_an_older_candidate_is_never_a_downgrade(host):
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:28.0.0-1")
    _run(host)
    assert _state(host, "run").startswith("current ")


@needs_bash
def test_falco_is_restarted_and_checked(host):
    _pkgs(host, **DOCKER, falco="0.42.0")
    _cands(host, falco="0.42.1")
    result = _run(host)
    assert "Updated and checked: falco" in result.stdout
    assert "is-active --quiet falco-modern-bpf.service" in (host / "systemctl.log").read_text()
    # Docker was not touched, so the portal was not restarted.
    assert "up -d" not in (host / "docker.log").read_text()


@needs_bash
def test_without_dockers_packages_nothing_is_managed(host):
    result = _run(host)
    assert "nothing to update" in result.stdout
    assert _state(host, "run").startswith("not-managed ")


@needs_bash
def test_the_report_is_one_safe_line_per_component(host):
    _pkgs(host, **DOCKER, falco="0.42.0")
    _cands(host, docker_ce="5:29.2.0-1")
    _run(host)
    lines = _run(host, "report").stdout.splitlines()
    comps = [ln.split()[0] for ln in lines]
    assert comps == [
        "component=engine",
        "component=containerd",
        "component=falco",
        "component=ubuntu",
    ]
    docker = dict(w.split("=", 1) for w in lines[0].split())
    assert docker["version"] == "5:29.2.0-1" and docker["result"] == "updated"
    assert docker["from"] == "5:29.1.0-1" and docker["run"] == "updated"


@needs_bash
def test_a_strange_version_never_reaches_the_report(host):
    _pkgs(host, docker_ce="5:29.1.0-1$(touch pwned);x", docker_ce_cli="1")
    line = _run(host, "report").stdout.splitlines()[0]
    assert "$(" not in line and ";" not in line
    assert not Path("pwned").exists()


def test_the_timer_and_the_agent_report_are_wired():
    start = (POC / "start-portal.sh").read_text()
    assert 'host-updates.sh" install-timer' in start
    script = (POC / "host-updates.sh").read_text()
    assert "OnCalendar=Sun *-*-* 04:30:00" in script and "Persistent=true" in script
    # Never at the same time as an update or a server task: the agent's lock.
    assert 'LOCK="${HOST_UPDATES_LOCK:-/run/hoa-portal-agent.lock}"' in script
    assert "flock -w 1800 8" in script
    agent = (POC / "portal-agent.sh").read_text()
    assert 'host-updates.sh" report' in agent
    assert 'case "$comp" in engine|compose|containerd|buildx|falco|ubuntu) ;;' in agent
    assert "'hostpkg_at', :'now'" in agent


# --- The panel and the health check ------------------------------------------------------------


def _report(**extra):
    from core.models import UpdateStatus

    now = int(timezone.now().timestamp())
    states = {
        "run_at": str(now),
        "guard_at": str(now),
        "hostpkg_at": str(now),
        "guard_cloudflared": {"state": "healthy", "running": "2026.12.0", "pinned": "2026.12.0"},
        "guard_clamav": {"state": "healthy", "running": "1.5.5", "pinned": "1.5.5"},
        "guard_postgres": {
            "state": "healthy",
            "running": "16.16-alpine",
            "pinned": "16.16-alpine",
            "event": "updated",
            "event_a": "16.15-alpine",
            "event_b": "16.16-alpine",
            "event_at": str(now - 3600),
        },
        "hostpkg_engine": {
            "version": "5:29.2.0-1",
            "result": "updated",
            "at": str(now - 86400),
            "from": "5:29.1.0-1",
            "to": "5:29.2.0-1",
            "run": "updated",
            "run_at": str(now - 86400),
        },
        "hostpkg_ubuntu": {
            "version": "24.04",
            "at": str(now - 3600),
            "pending": "3",
            "security": "0",
        },
    }
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(states.get(key), dict):
            states[key] = {**states[key], **value}
        else:
            states[key] = value
    UpdateStatus.objects.update_or_create(
        pk=1, defaults={"host_security": states, "agent_seen_at": timezone.now()}
    )
    return now


@pytest.mark.django_db
def test_the_panel_lists_each_component_with_its_last_change():
    from core import updates_panel

    _report()
    info = updates_panel.panel()
    names = [r["name"] for r in info["rows"]]
    assert names == [
        "Portal",
        "Tunnel connector",
        "Malware scanner",
        "Database",
        "Container engine",
        "Ubuntu security updates",
    ]
    rows = {r["key"]: r for r in info["rows"]}
    assert rows["postgres"]["change"] == "Updated from 16.15-alpine to 16.16-alpine"
    assert rows["engine"]["change"] == "Updated from 5:29.1.0-1 to 5:29.2.0-1"
    assert rows["ubuntu"]["change"] == "Nothing waiting (3 other updates not installed)"
    assert not info["problems"]


@pytest.mark.django_db
def test_no_report_means_no_panel_and_no_check():
    from core import health, updates_panel

    assert updates_panel.panel() is None
    assert health._server_updates() is None


@pytest.mark.django_db
def test_the_check_passes_when_all_is_well():
    from core import health

    assert "server_updates" in [k for k, _l, _f in health.CHECKS]
    _report()
    ok, detail = health._server_updates()
    assert ok and "last weekly run: updated and checked" in detail


@pytest.mark.django_db
def test_a_rolled_back_weekly_update_fails_until_a_later_good_run():
    from core import health

    now = int(timezone.now().timestamp())
    rolled = {
        "attention": "rolled-back",
        "result": "rolled-back",
        "at": str(now - 60),
        "from": "5:29.3.0-1",
        "to": "5:29.2.0-1",
        "run": "rolled-back",
        "run_at": str(now - 60),
    }
    _report(hostpkg_engine=rolled)
    ok, detail = health._server_updates()
    assert not ok
    assert "Container engine: 5:29.3.0-1 did not work; went back to 5:29.2.0-1" in detail
    # A later run that was busy or skipped leaves it (SIR-501); one that checked clears it.
    _report(hostpkg_engine={**rolled, "run": "skipped-unhealthy", "run_at": str(now)})
    assert health._server_updates()[0] is False
    _report(hostpkg_engine={**rolled, "attention": "", "run": "current", "run_at": str(now)})
    assert health._server_updates()[0] is True


@pytest.mark.django_db
def test_a_held_back_clamav_and_an_unhealthy_database_after_an_update_fail():
    from core import health

    now = int(timezone.now().timestamp())
    _report(guard_clamav={"held": "1.5.4", "pinned": "1.5.5", "running": "1.5.4"})
    ok, detail = health._server_updates()
    assert not ok and "Malware scanner: Held back: 1.5.5 was not healthy, so 1.5.4 runs" in detail
    _report(guard_postgres={"state": "bad", "bad_since": str(now - 600)})
    ok, detail = health._server_updates()
    assert not ok and "Database: Not healthy since the update to 16.16-alpine" in detail


@pytest.mark.django_db
def test_a_stopped_weekly_run_and_stopped_ubuntu_updates_fail():
    from core import health

    now = int(timezone.now().timestamp())
    _report(hostpkg_engine={"run": "current", "run_at": str(now - 16 * 86400)})
    ok, detail = health._server_updates()
    assert not ok and "has not run for over two weeks" in detail
    _report(hostpkg_ubuntu={"at": str(now - 4 * 86400)})
    ok, detail = health._server_updates()
    assert not ok and "Automatic security updates have not run for 4 days" in detail


@pytest.mark.django_db
def test_the_tunnel_is_left_to_its_own_check():
    from core import health

    _report(guard_cloudflared={"held": "2026.11.1"})
    assert health._server_updates()[0] is True


@pytest.mark.django_db
def test_strange_values_never_reach_the_panel():
    from core import updates_panel

    _report(
        hostpkg_engine={"version": "<b>x</b>", "result": "<script>", "run": "evil"},
        guard_clamav={"running": "1.5.5'; drop", "state": "evil"},
    )
    rows = {r["key"]: r for r in updates_panel.panel()["rows"]}
    assert rows["engine"]["version"] == "" and rows["engine"]["change"] == ""
    assert rows["clamav"]["version"] == "1.5.5"  # the pinned one; the running value is refused


@pytest.mark.django_db
def test_the_updates_page_shows_the_panel_to_sysadmins_only(client):
    from community.models import Role
    from community.tests.factories import LotFactory, make_member
    from core import sysadmin

    _report()
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(sysadmin.url("updates")).content.decode()
    panel = page.split('id="server-updates"', 1)[1].split("</section>", 1)[0]
    assert "Container engine" in panel and "Updated from 5:29.1.0-1 to 5:29.2.0-1" in panel
    assert "Last weekly run" in panel and ".sh" not in panel and "sudo" not in panel
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    assert 'id="server-updates"' not in client.get(sysadmin.url("updates")).content.decode()


@pytest.mark.django_db
def test_a_failing_check_opens_the_panel_and_marks_the_area():
    from core import sysadmin
    from core.dashboard import CHECK_ACTIONS, CHECK_IMPACT

    assert CHECK_ACTIONS["server_updates"][1:] == ("area:updates", "#server-updates")
    assert CHECK_IMPACT["server_updates"]
    assert sysadmin.check_href({"anchor": "server-updates"}).endswith("#server-updates")


def test_weekly_and_daily_limits():
    from core import updates_panel

    assert updates_panel.WEEKLY_LATE_DAYS == 15 and updates_panel.UBUNTU_LATE_DAYS == 3
    assert datetime.timedelta(days=1) == updates_panel.AFTER_UPDATE


@needs_bash
def test_a_rollback_needs_a_person_until_a_run_really_checks_again(host):
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    (host / "unhealthy_after").write_text("")
    (host / "rollback_heals").write_text("")
    _run(host)
    assert _state(host, "attention").startswith("rolled-back ")
    (host / "unhealthy").write_text("")
    _run(host, now=NOW + 604800)  # skipped: the portal is unhealthy
    assert _state(host, "attention").startswith("rolled-back ")
    line = dict(w.split("=", 1) for w in _run(host, "report").stdout.splitlines()[0].split())
    assert line["attention"] == "rolled-back" and line["run"] == "skipped-unhealthy"
    (host / "unhealthy").unlink()
    (host / "unhealthy_after").unlink()
    _cands(host, docker_ce="5:29.1.0-1", docker_ce_cli="5:29.1.0-1")
    _run(host, now=NOW + 2 * 604800)
    assert _state(host, "attention") == ""


@needs_bash
def test_falco_is_updated_with_the_install_answers(host):
    script = (POC / "host-updates.sh").read_text()
    assert (
        "export FALCO_FRONTEND=noninteractive FALCO_DRIVER_CHOICE=modern_ebpf FALCOCTL_ENABLED=no"
        in script
    )
    assert "TimeoutStartSec=7200" in script
    agent = (POC / "portal-agent.sh").read_text()
    assert "! systemctl is-enabled --quiet hoa-host-updates.timer" in agent


@pytest.mark.django_db
def test_a_file_store_on_r2_has_no_row_and_no_problem():
    from core import health, updates_panel

    _report(guard_seaweedfs={"state": "absent", "running": "", "pinned": "4.57", "bad_since": "1"})
    keys = [r["key"] for r in updates_panel.panel()["rows"]]
    assert "seaweedfs" not in keys
    assert health._server_updates()[0] is True


@pytest.mark.django_db
def test_a_missing_weekly_timer_fails():
    from core import health

    _report(hostpkg_engine={"timer": "disabled"})
    ok, detail = health._server_updates()
    assert not ok and "is not set up on the server" in detail
    _report(hostpkg_engine={"timer": "enabled"})
    assert health._server_updates()[0] is True


@pytest.mark.django_db
def test_only_the_part_that_failed_is_a_problem():
    """Catch-up #419 (SIR-502, BUG-002): every part's report carries the run's attention."""
    from core import updates_panel

    now = int(timezone.now().timestamp())
    attention = {"attention": "rolled-back", "run": "rolled-back", "run_at": str(now)}
    engine = {**attention, "result": "rolled-back", "from": "5:29.3.0-1", "to": "5:29.2.0-1"}
    falco = {**attention, "version": "0.42.0", "result": "updated", "at": str(now - 86400)}
    _report(hostpkg_engine=engine, hostpkg_falco=falco)
    assert [r["key"] for r in updates_panel.panel()["problems"]] == ["engine"]
    # No part says it was the one: said once.
    _report(hostpkg_engine=attention, hostpkg_falco=falco)
    (row,) = updates_panel.panel()["problems"]
    assert row["problem"] == "An update did not work and was undone"


@pytest.mark.django_db
def test_ubuntus_updates_that_never_ran_are_a_problem_and_others_leave_out_security():
    from core import updates_panel

    _report(hostpkg_ubuntu={"at": "", "pending": "5", "security": "2"})
    (row,) = updates_panel.panel()["problems"]
    assert row["key"] == "ubuntu" and "No record" in row["problem"]
    assert row["change"] == "2 security updates waiting (3 other updates not installed)"


def test_a_time_too_far_ahead_never_fails_the_page():
    from core import updates_panel

    assert updates_panel._when("999999999999") is None
    assert updates_panel._when("1798000000") is not None


@needs_bash
@pytest.mark.parametrize(
    ("outage", "state"),
    [(True, "running/unhealthy"), (True, "restarting/unhealthy"), (False, "running/unhealthy")],
)
def test_a_tunnel_outage_never_undoes_a_docker_update(host, outage, state):
    """#419 EXP-002: the update stays while the server can't reach Cloudflare either; a
    tunnel that stays away while it can is the update's doing, and it is undone."""
    if outage:
        (host / "cloudflare_down").touch()
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    docker = host / "bin" / "docker"
    ps, inspect = '  *" ps -q "*)', '  *"inspect -f {{.State.Status}}/"*'
    after = 'grep -q only-upgrade "$VM/apt.log" 2>/dev/null'
    tunnel = (
        '  *"ps -q cloudflared") echo cf ;;\n'
        f'{inspect}" cf") if {after}; then echo {state}; '
        "else echo running/healthy; fi ;;\n"
    )
    assert ps in docker.read_text()
    docker.write_text(docker.read_text().replace(ps, tunnel + ps, 1))
    result = _run(host)
    undone = "allow-downgrades" in (host / "apt.log").read_text()
    assert undone is not outage, result.stderr
    # The tunnel was never checked, so the result says so and clears no mark (stand-in SIR-6001).
    assert _state(host, "run").startswith("updated-unchecked ") is outage


def _later(host: Path) -> str:
    p = host / "later.log"
    return p.read_text() if p.exists() else ""


def _tunnel_away(host: Path) -> None:
    """The portal is healthy, its tunnel connector is not, while $VM/away exists."""
    docker = host / "bin" / "docker"
    ps = '  *" ps -q "*)'
    docker.write_text(
        docker.read_text().replace(
            ps,
            '  *"ps -q cloudflared") echo cf ;;\n'
            '  *"inspect -f {{.State.Status}}/"*" cf") [ -f "$VM/away" ] '
            '&& { grep . "$VM/away" || echo running/unhealthy; } || echo running/healthy ;;\n' + ps,
            1,
        )
    )
    apt = host / "bin" / "apt-get"
    ending = '[ -f "$VM/unhealthy_after" ]'
    assert ending in apt.read_text()
    apt.write_text(
        apt.read_text().replace(
            ending, 'case "$*" in *only-upgrade*) touch "$VM/away" ;; esac\n' + ending, 1
        )
    )


@needs_bash
@pytest.mark.parametrize(
    "ending", ["checked", "outage", "undone", "exited", "exited-outage", "changed"]
)
def test_an_update_kept_in_an_outage_is_checked_again(host, ending):
    """#515: a package that broke the connector stayed for good."""
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    _tunnel_away(host)
    (host / "cloudflare_down").touch()
    _run(host)
    assert _state(host, "run").startswith("updated-unchecked ")
    assert "--on-active=6h" in _later(host) and _later(host).rstrip().endswith(" recheck")
    (host / "later.log").unlink()
    if ending == "checked":
        (host / "away").unlink()
        (host / "cloudflare_down").unlink()
    elif ending in ("undone", "exited"):
        (host / "cloudflare_down").unlink()
        if ending == "exited":  # not even running (stand-in SIR-659)
            (host / "away").write_text("exited/none\n")
    elif ending == "exited-outage":  # SIR-707
        (host / "away").write_text("exited/none\n")
    elif ending == "changed":
        _pkgs(host, docker_ce="5:29.3.0-1")
    result = _run(host, "recheck")
    undone = "allow-downgrades" in (host / "apt.log").read_text()
    assert undone is (ending in ("undone", "exited")), result.stderr
    assert bool(_state(host, "unchecked")) is (ending in ("outage", "exited-outage"))
    assert (
        _state(host, "run").split()[0]
        == {
            "checked": "updated",
            "outage": "updated-unchecked",
            "exited-outage": "updated-unchecked",
            "undone": "rolled-back",
            "exited": "failed",  # away with the earlier version too: someone is told
            "changed": "updated-unchecked",
        }[ending]
    )
    if ending == "undone":
        # The tunnel stays away with the earlier version too: not the update's doing, so it
        # is tried again soon and the message says what was seen (#503 EXP-002).
        assert "still not connected" in result.stderr and " retry" in _later(host)
        # Once: the next try undone in the same way waits for the weekly run.
        (host / "later.log").unlink()
        _pkgs(host, **DOCKER)
        (host / "away").unlink()
        assert "tried again already" in _run(host).stderr and not _later(host)
    elif ending in ("outage", "exited-outage"):
        assert _later(host).rstrip().endswith(" recheck")
    else:
        assert not _later(host)


@needs_bash
def test_a_later_check_undoes_nothing_for_another_fault(host):
    """Stand-in SIR-004: a worker unhealthy six hours later took a good Docker update back."""
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    _tunnel_away(host)
    (host / "cloudflare_down").touch()
    _run(host)
    (host / "later.log").unlink()
    (host / "cloudflare_down").unlink()
    (host / "unhealthy").write_text("")
    result = _run(host, "recheck")
    assert "allow-downgrades" not in (host / "apt.log").read_text()
    assert "Not checked:" in result.stderr and _later(host).rstrip().endswith(" recheck")
    assert _state(host, "unchecked")


@needs_bash
def test_a_paused_server_is_left_alone_and_says_so(host):
    """#419 EXP-001."""
    script = (POC / "host-updates.sh").read_text()
    paused = host / "paused"
    paused.touch()
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    result = _run(host, env={"HOST_UPDATES_PAUSED": str(paused)})
    assert "not updating" in result.stdout and not (host / "apt.log").exists()
    report = _run(host, "report", env={"HOST_UPDATES_PAUSED": str(paused)}).stdout
    assert "timer=paused" in report
    assert "/etc/hoa-portal/host-updates-paused" in (POC / "portal-agent.sh").read_text()
    # The holds are read again before the containers are brought back (SIR-504), and the first
    # install starts the "not run for over two weeks" clock (SIR-002).
    assert script.index("  compose_now >/dev/null") < script.index('"${COMPOSE[@]}" up -d --wait')
    assert '[ -s "$DIR/run" ] || record_run waiting' in script


@pytest.mark.django_db
def test_a_paused_weekly_update_is_a_problem_in_its_own_words():
    from core import updates_panel

    _report(hostpkg_engine={"timer": "paused"})
    ok, words = updates_panel.check()
    assert not ok and "is paused on the server" in words
    # The run's own words are known, so the card never says "not known" (stand-in SIR-4904).
    for run in ("waiting", "paused", "updated-unchecked"):
        _report(hostpkg_engine={"timer": "enabled", "run": run, "run_at": str(NOW)})
        assert updates_panel.panel()["run"] == run


def test_a_restart_starts_the_newer_connector_already_installed():
    """Stand-in SIR-6051: the health check says to restart the portal, which left the tunnel."""
    script = (POC / "restart-portal.sh").read_text()
    start = '"${COMPOSE[@]}" up -d --no-deps --pull never cloudflared'
    assert script.index("restart web worker") < script.index(start)
    assert script.index(start) < script.rindex("\ncloudflared_edge_only")
    # A tunnel that didn't start is named in the last line, the task's result (SIR-513).
    assert script.rstrip().endswith('the site answers.$TUNNEL_NOTE"')
    # One that started and never connects is named too (#515).
    assert script.index(start) < script.index("! tunnel_connected; then")


@needs_bash
@pytest.mark.parametrize("when", ["before", "during the wait"])
def test_a_check_paused_meanwhile_undoes_nothing_and_looks_again(host, when):
    """0.177.1 SIR-504: it asked only before it waited its turn, and never looked again."""
    _pkgs(host, **DOCKER)
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    _tunnel_away(host)
    (host / "cloudflare_down").touch()
    _run(host)
    (host / "later.log").unlink()
    (host / "cloudflare_down").unlink()  # the check would undo the update now
    paused = host / "paused"
    if when == "before":
        paused.touch()
    else:
        flock = host / "bin" / "flock"
        flock.write_text(f"#!/bin/bash\ntouch {paused}\n")
        flock.chmod(0o755)
    result = _run(host, "recheck", env={"HOST_UPDATES_PAUSED": str(paused)})
    assert "not checking" in result.stdout
    assert "allow-downgrades" not in (host / "apt.log").read_text()
    assert _state(host, "unchecked") and _later(host).rstrip().endswith(" recheck")


@needs_bash
def test_a_check_after_an_outage_leaves_intrusion_monitoring_alone(host):
    """0.177.1 SIR-508: a tunnel that stayed away took a good Falco update back too."""
    _pkgs(host, **DOCKER, falco="0.41.0")
    _cands(host, docker_ce="5:29.2.0-1", falco="0.42.0")
    _tunnel_away(host)
    (host / "cloudflare_down").touch()
    _run(host)
    assert _state(host, "run").startswith("updated-unchecked ")
    assert _state(host, "unchecked") == "docker-ce 5:29.1.0-1 5:29.2.0-1"


def _kept_in_an_outage(host, **versions):
    _pkgs(host, **{**DOCKER, **versions})
    _cands(host, docker_ce="5:29.2.0-1", docker_ce_cli="5:29.2.0-1")
    _tunnel_away(host)
    (host / "cloudflare_down").touch()
    _run(host)
    assert _state(host, "unchecked")
    (host / "later.log").unlink()


@needs_bash
def test_the_weekly_run_checks_a_kept_update_first(host):
    """#597 point 2: a restart dropped the six-hour check, and the weekly run stopped before it."""
    _kept_in_an_outage(host)
    (host / "cloudflare_down").unlink()
    result = _run(host)  # the tunnel stays away though Cloudflare answers: undone, not redone
    log = (host / "apt.log").read_text()
    assert log.count("allow-downgrades") == 1 and log.count("--only-upgrade") == 1, result.stderr
    assert _state(host, "run").startswith("rolled-back ")
    script = (POC / "host-updates.sh").read_text()
    assert "OnBootSec=15min" in script and "enable --now hoa-host-updates-boot.timer" in script


@needs_bash
def test_an_update_of_the_monitoring_alone_is_not_called_unchecked(host):
    """0.183.1 SIR-506: the check of the kept update, just before, still found the outage."""
    _kept_in_an_outage(host, falco="0.41.0")
    _cands(host, falco="0.42.0")
    waits = host / "bin" / "systemd-run"  # the tunnel is back right after that check
    waits.write_text(f'#!/usr/bin/env bash\nrm -f "{host}/away"\n')
    result = _run(host)
    assert _state(host, "run").startswith("updated "), result.stdout + result.stderr
    assert not _state(host, "unchecked")  # the tunnel is up: the earlier update is checked too


@needs_bash
def test_only_one_check_waits_at_a_time(host):
    _kept_in_an_outage(host)
    systemctl = host / "bin" / "systemctl"
    systemctl.write_text(
        '#!/usr/bin/env bash\ncase "$*" in list-units*) echo "hoa-host-updates-recheck-1.timer" ;; '
        "esac\n"
    )
    _run(host)
    assert not _later(host) and _state(host, "unchecked")


@needs_bash
def test_a_second_try_that_cannot_start_is_not_used_up(host):
    """#597 point 3."""
    _kept_in_an_outage(host)
    (host / "cloudflare_down").unlink()
    _run(host, "recheck")
    assert _state(host, "retry") and not _state(host, "retried")
    (host / "later.log").unlink()
    (host / "unhealthy").touch()
    _run(host, "retry")
    assert _state(host, "retry") and _later(host).rstrip().endswith(" retry")
    (host / "unhealthy").unlink()
    (host / "later.log").unlink()
    (host / "away").unlink()
    assert "tried again already" in _run(host, "retry").stderr
    assert not _state(host, "retry") and not _later(host)
    before = (host / "apt.log").read_text()
    _run(host, "retry")  # nothing is owed any more
    assert (host / "apt.log").read_text() == before


@needs_bash
def test_a_tunnel_check_clears_no_earlier_warning(host):
    """#597 point 4: it never looked at Falco."""
    _kept_in_an_outage(host)
    folder = next(p.parent for p in host.rglob("unchecked"))
    (folder / "attention").write_text("failed 1\n")
    (host / "away").unlink()
    (host / "cloudflare_down").unlink()
    _run(host, "recheck")
    assert _state(host, "run").startswith("updated ")
    assert _state(host, "attention").startswith("failed")
