"""infra/cloudflare/apply.py --cutover / --rollback (owner 2026-12-01): the portal's
hostnames move to the production tunnel only after a dry run, only when the tunnel
is connected and the portal answers, with a rollback file written first; MX, TXT and
DKIM records are never touched and no record content is printed."""

from __future__ import annotations

import json
import os
import stat

import pytest

from core.tests.test_cloudflare_edge import ACCOUNT, TOKEN, ZONE, cf_apply

TID = "11111111-2222-3333-4444-555555555555"
OLD_IP = "192.0.2.44"  # documentation range (RFC 5737)


class FakeZone:
    def __init__(self, *, connections=2, deny=()):
        self.deny = set(deny)
        self.records = [
            {
                "id": "r1",
                "type": "A",
                "name": "example.org",
                "content": OLD_IP,
                "proxied": True,
                "ttl": 1,
            },
            {
                "id": "r2",
                "type": "A",
                "name": "www.example.org",
                "content": OLD_IP,
                "proxied": True,
                "ttl": 1,
            },
            {
                "id": "r3",
                "type": "MX",
                "name": "example.org",
                "content": "mx.mail.example.net",
                "ttl": 1,
            },
            {"id": "r4", "type": "TXT", "name": "example.org", "content": "v=spf1 -all", "ttl": 1},
            {
                "id": "r5",
                "type": "CNAME",
                "name": "s1._domainkey.example.org",
                "content": "dkim.example.net",
                "ttl": 1,
            },
        ]
        self.tunnels = [{"id": TID, "name": "prod", "connections": [{}] * connections}]
        self.config = {
            "ingress": [
                {"hostname": "dev.example.org", "service": "http://web:8000"},
                {"service": "http_status:404"},
            ]
        }
        self.calls = []
        self.next_id = 10

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != "GET"]

    def __call__(self, method, url, headers, body):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        path = url.removeprefix(cf_apply.API)
        data = json.loads(body) if body else None
        self.calls.append((method, path, data))
        for prefix in self.deny:
            if prefix in path:
                return 403, {"success": False, "errors": [{"code": 10000}]}
        ok = lambda r: (200, {"success": True, "result": r})  # noqa: E731
        if path.startswith("/zones?name="):
            return ok([{"id": ZONE, "account": {"id": ACCOUNT}}])
        if path.startswith(f"/accounts/{ACCOUNT}/cfd_tunnel?"):
            return ok(self.tunnels)
        if path == f"/accounts/{ACCOUNT}/cfd_tunnel/{TID}/configurations":
            if method == "PUT":
                self.config = data["config"]
                return ok({"config": self.config})
            return ok({"config": self.config})
        base = f"/zones/{ZONE}/dns_records"
        if path.startswith(base):
            if method == "GET":
                return ok(self.records)
            if method == "POST":
                if data["type"] == "CNAME" and any(
                    r["name"] == data["name"] and r["type"] in ("A", "AAAA") for r in self.records
                ):
                    return 400, {"success": False, "errors": [{"code": 81053, "message": "exists"}]}
                self.next_id += 1
                self.records.append({**data, "id": f"r{self.next_id}"})
                return ok(data)
            if method == "DELETE":
                rid = path.rsplit("/", 1)[1]
                self.records = [r for r in self.records if r["id"] != rid]
                return ok({"id": rid})
        return 404, {"success": False, "errors": [{"code": 7003}]}


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)


def cutover(fake, *extra, fetch=lambda url: 200, rollback=None):
    args = [
        "--zone",
        "example.org",
        "--portal-host",
        "example.org",
        "--alias-host",
        "www.example.org",
        "--cutover",
        "--tunnel",
        "prod",
        "--check-url",
        "https://dev.example.org/healthz",
        *extra,
    ]
    if rollback:
        args += ["--rollback-file", str(rollback)]
    return cf_apply.main(args, transport=fake, fetch=fetch)


def portal_records(fake):
    return sorted(
        (r["name"], r["type"])
        for r in fake.records
        if r["name"] in ("example.org", "www.example.org") and r["type"] in ("A", "AAAA", "CNAME")
    )


def test_the_dry_run_shows_the_exact_changes_and_makes_none(capsys):
    fake = FakeZone()
    assert cutover(fake) == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert (
        "add: example.org -> http://web:8000" in out
        and "add: www.example.org -> http://web:8000" in out
    )
    assert "example.org: replace 1 record(s) (A) with a proxied CNAME to the tunnel" in out
    assert OLD_IP not in out and TOKEN not in out


def test_apply_moves_the_hosts_writes_a_rollback_and_rollback_restores(tmp_path, capsys):
    fake = FakeZone()
    rb = tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    assert stat.S_IMODE(os.stat(rb).st_mode) == 0o600
    saved = json.loads(rb.read_text())
    assert {(r["name"], r["type"]) for r in saved["records"]} == {
        ("example.org", "A"),
        ("www.example.org", "A"),
    }
    assert portal_records(fake) == [("example.org", "CNAME"), ("www.example.org", "CNAME")]
    assert all(
        r["content"] == f"{TID}.cfargotunnel.com" and r["proxied"]
        for r in fake.records
        if r["type"] == "CNAME" and r["name"] in ("example.org", "www.example.org")
    )
    hosts = [r.get("hostname") for r in fake.config["ingress"]]
    assert hosts == ["dev.example.org", "example.org", "www.example.org", None]  # catch-all last
    # Mail and DKIM records untouched.
    assert {r["id"] for r in fake.records} >= {"r3", "r4", "r5"}
    assert OLD_IP not in capsys.readouterr().out
    # Nothing left to do.
    assert cutover(fake, "--check") == 0
    # Rollback puts the A records and the old ingress back.
    assert (
        cf_apply.main(
            [
                "--zone",
                "example.org",
                "--portal-host",
                "example.org",
                "--rollback",
                str(rb),
                "--apply",
            ],
            transport=fake,
        )
        == 0
    )
    assert portal_records(fake) == [("example.org", "A"), ("www.example.org", "A")]
    assert [r.get("hostname") for r in fake.config["ingress"]] == ["dev.example.org", None]
    assert {r["id"] for r in fake.records} >= {"r3", "r4", "r5"}


def test_refused_without_connections_or_a_healthy_portal(tmp_path, capsys):
    fake = FakeZone(connections=0)
    assert cutover(fake, "--apply", rollback=tmp_path / "a.json") == 1
    assert fake.writes() == [] and not (tmp_path / "a.json").exists()
    assert "no active connections" in capsys.readouterr().out
    fake = FakeZone()
    assert cutover(fake, "--apply", fetch=lambda url: 502, rollback=tmp_path / "b.json") == 1
    assert fake.writes() == [] and "answered 502" in capsys.readouterr().out


def test_missing_permissions_are_named(capsys):
    fake = FakeZone(deny=["/dns_records"])
    cutover(fake)
    assert "Zone → DNS: Edit" in capsys.readouterr().out
    fake = FakeZone(deny=["/cfd_tunnel"])
    cutover(fake)
    assert "Account → Cloudflare Tunnel: Edit" in capsys.readouterr().out


def _rollback(fake, rb):
    return cf_apply.main(
        ["--zone", "example.org", "--portal-host", "example.org", "--rollback", str(rb), "--apply"],
        transport=fake,
    )


def test_rollback_removes_a_record_the_cutover_created_on_a_new_name(tmp_path):
    # BUG-006 (0.56.0 review): www had no record before; its new CNAME stayed.
    fake = FakeZone()
    fake.records = [r for r in fake.records if r["name"] != "www.example.org"]
    rb = tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    assert json.loads(rb.read_text())["created"] == ["www.example.org"]
    assert portal_records(fake) == [("example.org", "CNAME"), ("www.example.org", "CNAME")]
    assert _rollback(fake, rb) == 0
    assert portal_records(fake) == [("example.org", "A")]
    assert {r["id"] for r in fake.records} >= {"r3", "r4", "r5"}


def test_an_older_rollback_file_restores_the_saved_names_and_says_what_it_cannot_tell(
    tmp_path, capsys
):
    fake = FakeZone()
    fake.records = [r for r in fake.records if r["name"] != "www.example.org"]
    rb = tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    old = json.loads(rb.read_text())
    del old["created"]  # a file written before the list was kept
    older = tmp_path / "older.json"
    older.write_text(json.dumps(old))
    capsys.readouterr()
    assert _rollback(fake, older) == 0
    out = capsys.readouterr().out
    assert "can't tell about: www.example.org" in out
    # The saved name is restored; the unknown one is left for a person.
    assert portal_records(fake) == [("example.org", "A"), ("www.example.org", "CNAME")]
