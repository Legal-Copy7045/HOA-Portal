"""0.119.0 (owner 2026-12-16): the guided change of an installed portal's address,
infra/poc/set-portal-address.sh. It changes exactly the three settings the address
lives in, recreates web and worker (a restart does not reread .env), checks the
site answers at the new address and puts the three back when it does not."""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404 - runs bash on a fixed snippet
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")
SCRIPT = ROOT / "infra/poc/set-portal-address.sh"
KEYS = {"DJANGO_ALLOWED_HOSTS", "DJANGO_CSRF_TRUSTED_ORIGINS", "PORTAL_BASE_URL"}


def _text() -> str:
    return SCRIPT.read_text()


def test_it_changes_only_the_three_address_settings_through_the_helper():
    text = _text().replace("\\\n", " ")
    updates = [ln for ln in text.splitlines() if ln.strip().startswith("env_update ")]
    assert len(updates) == 1
    written = set(re.findall(r"(?<![$\w])([A-Z][A-Z0-9_]{2,})\b", updates[0]))
    assert written == KEYS
    assert "KEYS=(DJANGO_ALLOWED_HOSTS DJANGO_CSRF_TRUSTED_ORIGINS PORTAL_BASE_URL)" in text
    assert 'env_undo .env "$BACKUP" "address settings" "${KEYS[@]}"' in text
    assert "cp -p .env" not in text and "> .env" not in text


def test_settings_read_the_three_and_the_health_check_asks_for_the_new_address():
    base = (ROOT / "core/settings/base.py").read_text()
    for key in KEYS:
        assert f'"{key}"' in base, key
    # The script puts the new address first: the container's health check asks for
    # the first allowed host, so "healthy" proves the new address answers.
    health = (ROOT / "docker/healthcheck.py").read_text()
    assert 'split(",")[0]' in health
    assert 'HOSTS=("$NEW")' in _text()


def test_it_recreates_rather_than_restarts_and_keeps_the_tunnel_network():
    text = _text()
    assert "up -d --no-deps --force-recreate web worker" in text
    assert "-f docker-compose.yml -f docker-compose.tunnel.yml" in text
    assert "compose restart" not in text.replace("`docker compose restart`", "")
    assert "cloudflared_edge_only" in text and "egress_firewall_refresh" in text


def test_it_asks_before_changing_and_checks_the_host_name():
    text = _text()
    assert 'hostname_ok "$NEW"' in text
    assert "Change the address now?" in text and "Nothing was changed." in text
    assert "Passkeys made on another address" in text


@pytest.mark.skipif(BASH is None, reason="bash not installed")
@pytest.mark.parametrize(
    ("given", "ok"),
    [
        ("oakcreekhoa.com", True),
        ("https://oakcreekhoa.com/", True),
        ("Example.ORG", True),
        ("localhost", False),
        ("evil.com;rm -rf /", False),
        ("a b.com", False),
    ],
    ids=["apex", "url", "upper", "no-dot", "injection", "space"],
)
def test_the_address_is_cleaned_and_checked_like_the_script_does(given, ok):
    snippet = (
        'source infra/poc/lib.sh; NEW="$1"; NEW="${NEW,,}"; NEW="${NEW#https://}"; '
        'NEW="${NEW%/}"; hostname_ok "$NEW"'
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", snippet, "x", given], cwd=ROOT, capture_output=True, check=False
    )
    assert (result.returncode == 0) is ok


def test_every_way_out_rolls_back_and_shreds_the_backup():
    """0.119.0 review BUG-001: a failed recreate rolls back like a site that does not
    answer, and the .env copy (every server secret) is shredded on any exit."""
    text = _text()
    assert "trap 'env_discard_backup \"$BACKUP\"' EXIT" in text
    assert "--force-recreate web worker || return 1" in text
    assert "if ! recreate || {" in text


def test_it_checks_the_new_address_reaches_the_portal_through_the_edge_first():
    """Review BUG-002: the container's health check cannot see the tunnel or DNS."""
    text = _text()
    edge = text.index('"https://$NEW/healthz"')
    assert edge < text.index("env_backup .env portal-address")
    assert "200|400)" in text and "Change the address anyway?" in text


def _healthy_fn() -> str:
    text = _text()
    start = text.index("healthy() {")
    return text[start : text.index("\n}\n", start) + 3]


@pytest.mark.parametrize(
    ("worker_status", "restarts_after", "ok"),
    [
        ("running", "0", True),
        ("restarting", "1", False),
        ("running", "2", False),
        ("exited", "0", False),
    ],
    ids=["steady", "crash-looping", "restarted", "exited"],
)
def test_success_needs_the_worker_up_as_well_as_web(worker_status, restarts_after, ok):
    """0.119 PR review (Aikido): web healthy with a dead or restarting worker is a
    failed change, so the script rolls back instead of printing Done."""
    stubs = (
        'COMPOSE=(fake_compose); sleep() { :; }; CNT="$(mktemp)"; trap \'rm -f "$CNT"\' EXIT\n'
        'fake_compose() { [ "$3" = web ] && echo aaa || echo bbb; }\n'
        "docker() {\n"
        '  case "$3" in\n'
        "    *Health*) echo healthy ;;\n"
        f"    *State.Status*) echo {worker_status} ;;\n"
        f'    *RestartCount*) [ -s "$CNT" ] && echo {restarts_after} '
        '|| { echo 0; echo x > "$CNT"; } ;;\n'
        "  esac\n"
        "}\n"
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", stubs + _healthy_fn() + "healthy"],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) is ok, result.stderr
