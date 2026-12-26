"""Catch-up #592 and #619: the server scripts' locks and Cloudflare's way back. Scripts run with
stand-ins for the system commands; nothing here touches the machine. Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import json
import os

import pytest

from core.tests.test_catch_up_part36_scripts import POC, _bash, token  # noqa: F401
from core.tests.test_cloudflare_cutover import (
    FakeZone,
    _rollback,
    cf_apply,
    cutover,
    portal_records,
)

pytestmark = pytest.mark.django_db


# --- Locks another local account can't hold ----------------------------------------------------


@pytest.mark.skipif(os.getuid() != 0, reason="the scripts run as root")
def test_the_locks_are_in_a_folder_only_root_opens(tmp_path):
    locks, env = tmp_path / "locks", tmp_path / "app" / ".env"
    env.parent.mkdir()
    env.write_text("KEPT=1\n")
    done = _bash(
        """source "$1"; a="$(root_lock_file settings "$2")"; b="$(root_lock_file update "$2")"
[ "$a" != "$b" ] && echo "$a" && exec 9<"$2" && flock -n 9 && env_update "$2/.env" NEW 1""",
        POC / "lib.sh",
        env.parent,
        HOA_LOCK_DIR=str(locks),
    )
    assert done.returncode == 0, done.stderr  # a lock held on the folder itself stops nothing
    assert done.stdout.startswith(str(locks)) and "NEW=1" in env.read_text()
    assert oct(locks.stat().st_mode)[-3:] == "700"
    assert {oct(f.stat().st_mode)[-3:] for f in locks.iterdir()} == {"600"}


@pytest.mark.skipif(os.getuid() != 0, reason="the scripts run as root")
def test_a_lock_folder_that_is_a_link_is_refused(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "locks").symlink_to(tmp_path / "elsewhere")
    done = _bash(
        'source "$1"; root_lock_file update /tmp',
        POC / "lib.sh",
        HOA_LOCK_DIR=str(tmp_path / "locks"),
    )
    assert done.returncode == 1 and not list((tmp_path / "elsewhere").iterdir())


def test_the_scripts_take_their_own_lock_first():
    copy = (POC / "send-test-copy.sh").read_text()
    assert copy.index("flock -n 7") < copy.index("drop_copy()")
    update = (POC / "update-portal.sh").read_text()
    assert 'exec 7<"$update_lock"' in update and 'exec 7<"$APP_DIR/.git"' not in update


@pytest.mark.parametrize(
    ("settings_say", "want"),
    [("PATH=/bin\nAPP_VERSION=abc1234\n", "abc1234"), ("APP_VERSION=dev\n", ""), ("", "")],
)
def test_a_web_that_does_not_answer_is_asked_through_its_container(tmp_path, settings_say, want):
    done = _bash(
        """set -euo pipefail; source "$1"; COMPOSE=(stand_in)
stand_in() { if [ "$1" = ps ]; then echo box1; else return 1; fi; }
docker() { [ "$*" = "${*/box1/}" ] || printf '%s' "$SAYS"; }
keep_running_version; echo "[${APP_VERSION:-}]\"""",
        POC / "lib.sh",
        SAYS=settings_say,
    )
    assert done.stdout.strip() == f"[{want}]", done.stderr
    healthy = (POC / "host-updates.sh").read_text()
    assert healthy.index("\n  keep_running_version") < healthy.index("up -d --wait")


@pytest.mark.parametrize(("state", "kept"), [("enabled 2", True), ("enabled 1", False)])
def test_the_backup_keys_line_stays_while_the_audit_rules_are_locked(tmp_path, state, kept):
    text = (POC / "backup.sh").read_text()
    part = text[text.index('AUDIT_RULES="${HOA_AUDIT_RULES') : text.index('\nmkdir -p "$BACKUP')]
    rules = tmp_path / "rules"
    rules.write_text("-w /etc/passwd -k identity\n")
    done = _bash(
        'augenrules() { return 1; }\nauditctl() { echo "$STATE"; }\nKEY_FILE=/root/k\n' + part,
        HOA_AUDIT_RULES=str(rules),
        STATE=state,
    )
    assert done.returncode == 0, done.stderr
    assert ("hoa_backup_key" in rules.read_text()) is kept
    assert "identity" in rules.read_text()


# --- Cloudflare ----------------------------------------------------------------------------------


def _back(saved, now, hosts=("example.org", "www.example.org")):
    got = cf_apply._rollback_ingress({"ingress": saved}, {"ingress": now}, set(hosts))
    return [(r.get("hostname"), r["service"]) for r in got["ingress"]]


def test_the_portals_routes_go_back_before_a_wildcard_made_since():
    www = {"hostname": "www.example.org", "service": "old"}
    wild = {"hostname": "*.example.org", "service": "wild"}
    notes = {"hostname": "notes.example.org", "service": "notes"}
    end = {"service": "http_status:404"}
    now = [notes, wild, www | {"service": "new"}, end]
    assert [h for h, _s in _back([www, end], now)] == [
        "notes.example.org",
        "www.example.org",
        "*.example.org",
        None,
    ]
    # A wildcard that was before it already stays before it.
    assert [h for h, _s in _back([wild, www, end], now)] == [
        "notes.example.org",
        "*.example.org",
        "www.example.org",
        None,
    ]


def test_other_services_keep_todays_order_after_a_rollback():
    a, b = ({"hostname": f"{x}.example.net", "service": x} for x in "ab")
    apex = {"hostname": "example.org", "service": "old"}
    end = {"service": "http_status:404"}
    got = _back([a, b, apex, end], [b, a, apex | {"service": "new"}, end])
    assert got == [
        ("b.example.net", "b"),
        ("a.example.net", "a"),
        ("example.org", "old"),
        (None, "http_status:404"),
    ]


def test_dns_stays_when_the_tunnel_cannot_be_read(token, tmp_path):
    fake, rb = FakeZone(), tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    records = json.dumps(fake.records, sort_keys=True)
    real = fake.__call__

    class Closed:
        def __call__(self, method, path, *args, **kw):
            if "cfd_tunnel" in path:
                raise cf_apply.ApiError(403, "denied")
            return real(method, path, *args, **kw)

    try:
        code = _rollback(Closed(), rb)
    except cf_apply.ApiError:
        code = 1
    assert code and json.dumps(fake.records, sort_keys=True) == records


def test_dns_goes_back_when_the_tunnel_was_deleted(token, tmp_path, capsys):
    fake, rb = FakeZone(), tmp_path / "rb.json"
    before = portal_records(fake)
    assert cutover(fake, "--apply", rollback=rb) == 0
    assert portal_records(fake) != before

    def without_tunnel(method, path, *args, **kw):
        if "cfd_tunnel" in path:
            raise cf_apply.ApiError(404, "not found")
        return fake(method, path, *args, **kw)

    assert _rollback(without_tunnel, rb) == 0
    assert portal_records(fake) == before
    assert "the tunnel no longer exists" in capsys.readouterr().out


def test_another_portals_rollback_file_is_not_the_way_back(tmp_path):
    new = tmp_path / "cloudflare-rollback-example.org-20261225T000000Z.json"
    state = {"tunnel_id": "t1", "records": [{"name": "example.org"}], "created": []}

    def save(stamp, **over):
        path = tmp_path / f"cloudflare-rollback-example.org-{stamp}.json"
        path.write_text(json.dumps({**state, **over}))
        return path

    save("20260101T000000Z", tunnel_id="t2")
    save("20260102T000000Z", records=[{"name": "test.example.org"}])
    (tmp_path / "cloudflare-rollback-example.org-20260103T000000Z.json").write_text("not json")
    mine = save("20260104T000000Z")
    assert cf_apply._earlier_rollbacks(new, "example.org", state) == [mine]
