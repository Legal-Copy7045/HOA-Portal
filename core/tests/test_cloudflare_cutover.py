"""infra/cloudflare/apply.py --cutover / --rollback (owner 2026-12-01): the portal's
hostnames move to the production tunnel only after a dry run, only when the tunnel
is connected and the portal answers, with a rollback file written first; MX, TXT and
DKIM records are never touched and no record content is printed."""

from __future__ import annotations

import http.client
import io
import json
import os
import stat
import urllib.error

import pytest

from core.tests.test_cloudflare_edge import ACCOUNT, TOKEN, ZONE, cf_apply

TID = "deadbeef-cafe-4bad-8ace-facefeedbead"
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
    assert hosts == ["example.org", "www.example.org", "dev.example.org", None]  # catch-all last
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


# --- CodeRabbit sweep (infra F006 to F010) ----------------------------------------------------


def _portal_first(fake):
    return [r for r in fake.config["ingress"] if r.get("hostname") == "example.org"]


@pytest.mark.parametrize(
    "rule",
    [
        {"hostname": "*.example.org", "service": "http://other:80"},
        {"hostname": "www.example.org", "path": "/healthz", "service": "http://web:8000"},
    ],
)
def test_a_portal_host_is_in_place_only_when_its_own_rule_answers_every_path(tmp_path, rule):
    fake = FakeZone()
    kept = {"hostname": "example.org", "service": "http://web:8000", "originRequest": {"x": 1}}
    late = {"hostname": "www.example.org", "service": "http://web:8000"}
    after = [] if "path" in rule else [late]
    fake.config = {"ingress": [kept, rule, *after, {"service": "http_status:404"}]}
    assert cutover(fake, "--apply", rollback=tmp_path / "rb.json") == 0
    ingress = fake.config["ingress"]
    assert ingress[:2] == [kept, late] and ingress[-1] == {"service": "http_status:404"}
    assert ("path" in rule) or rule in ingress  # someone else's wildcard is kept
    assert cutover(fake, "--check") == 0


class Failing:
    """The zone, answering ``status`` to matching writes."""

    def __init__(self, zone, method, part, *, status=500, code=0, after=0):
        self.zone, self.rule, self.after = zone, (method, part), after
        self.answer = status, {"success": False, "errors": [{"code": code}]}

    def __call__(self, method, url, headers, body):
        if method == self.rule[0] and self.rule[1] in url:
            if self.after <= 0:
                return self.answer
            self.after -= 1
        return self.zone(method, url, headers, body)


def test_a_failed_record_write_never_removes_the_working_records(tmp_path):
    fake = FakeZone()
    before = portal_records(fake)
    down = Failing(fake, "POST", "/dns_records")
    assert cutover(down, "--apply", rollback=tmp_path / "rb.json") == 1
    assert portal_records(fake) == before


def test_records_removed_first_come_back_when_the_new_one_is_refused(tmp_path):
    fake = FakeZone()
    before = portal_records(fake)
    posts = []

    def transport(method, url, headers, body):
        if method == "POST" and "/dns_records" in url:
            posts.append(json.loads(body)["type"])
            if len(posts) == 2:  # the conflict first, then a failure
                return 500, {"success": False, "errors": []}
        return fake(method, url, headers, body)

    assert cutover(transport, "--apply", rollback=tmp_path / "rb.json") == 1
    assert posts == ["CNAME", "CNAME", "A"] and portal_records(fake) == before


@pytest.mark.parametrize("error", [urllib.error.URLError("down"), TimeoutError(), ValueError()])
def test_records_removed_first_come_back_when_the_connection_drops(tmp_path, monkeypatch, error):
    fake = FakeZone()
    before = portal_records(fake)
    posts = []

    def urlopen(req, timeout):
        body = req.data
        if req.method == "POST" and "/dns_records" in req.full_url:
            posts.append(json.loads(body)["type"])
            if len(posts) == 2:
                raise error
        status, answer = fake(req.method, req.full_url, {"Authorization": f"Bearer {TOKEN}"}, body)
        text = io.BytesIO(json.dumps(answer).encode())
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "", {}, text)
        text.status = status
        return text

    monkeypatch.setattr(cf_apply.urllib.request, "urlopen", urlopen)
    rb = tmp_path / "rb.json"
    assert cutover(cf_apply.urllib_transport, "--apply", rollback=rb) == 1
    assert posts == ["CNAME", "CNAME", "A"] and portal_records(fake) == before


def test_a_removal_whose_answer_is_lost_puts_the_records_back(tmp_path, capsys):
    fake = FakeZone()
    before = portal_records(fake)

    def transport(method, url, headers, body):
        answer = fake(method, url, headers, body)
        return (599, {"success": False, "errors": []}) if method == "DELETE" else answer

    assert cutover(transport, "--apply", rollback=tmp_path / "rb.json") == 1
    assert portal_records(fake) == before
    assert "NOT be put back" not in capsys.readouterr().err


def test_one_old_record_that_cannot_come_back_does_not_stop_the_others(tmp_path, capsys):
    fake = FakeZone()
    first = next(r for r in fake.records if r["type"] == "A")
    fake.records.append({**first, "id": "extra", "type": "AAAA", "content": "2001:db8::1"})
    posts = []

    def transport(method, url, headers, body):
        if method == "POST" and "/dns_records" in url:
            posts.append(json.loads(body)["type"])
            if len(posts) in (2, 3):
                return 500, {"success": False, "errors": []}
        return fake(method, url, headers, body)

    assert cutover(transport, "--apply", rollback=tmp_path / "rb.json") == 1
    assert sorted(posts[2:]) == ["A", "AAAA"]
    assert "could NOT be put back" in capsys.readouterr().err


def test_a_rollback_keeps_the_tunnels_hosts_until_dns_is_back(tmp_path, capsys):
    fake = FakeZone()
    rb = tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    fake.calls.clear()
    fake.deny = {"/dns_records"}
    assert _rollback(fake, rb) == 1
    assert fake.writes() == [] and "nothing changed" in capsys.readouterr().out
    fake.deny = set()
    assert _rollback(Failing(fake, "DELETE", "/dns_records"), rb) == 1
    assert _portal_first(fake)  # the names still point at the tunnel, and it still answers
    assert _rollback(fake, rb) == 0 and not _portal_first(fake)


def test_another_managed_ruleset_in_the_phase_is_kept():
    phase = "http_request_firewall_managed"
    theirs = {"action": "execute", "action_parameters": {"id": "theirs"}, "expression": "true"}
    ours = {
        "description": "Free",
        "action": "execute",
        "action_parameters": {"id": "ours"},
        "expression": "true",
        "enabled": True,
    }
    sent = []

    def transport(method, url, headers, body):
        if method == "PUT":
            sent.append(json.loads(body)["rules"])
        rules = [{**theirs, "id": "1"}, {**ours, "id": "2", "enabled": False}]
        return 200, {"success": True, "result": {"rules": rules}}

    item = cf_apply.ruleset_item(cf_apply.Client(TOKEN, transport), ZONE, "WAF", phase, "p", [ours])
    assert item.status == "change"
    item.apply()
    assert sent == [[theirs, ours]]


def test_a_rollback_whose_record_write_fails_keeps_the_name_answering(tmp_path):
    """0.168.0 BUG-001: the names were emptied first, and nothing came back."""
    fake = FakeZone()
    rb = tmp_path / "rb.json"
    assert cutover(fake, "--apply", rollback=rb) == 0
    now, posts = portal_records(fake), []

    def transport(method, url, headers, body):
        if method == "POST" and "/dns_records" in url:
            posts.append(json.loads(body)["type"])
            if len(posts) == 1:
                return 599, {"success": False, "errors": []}
        return fake(method, url, headers, body)

    assert _rollback(transport, rb) == 1
    assert posts == ["A", "CNAME"] and portal_records(fake) == now
    assert _rollback(fake, rb) == 0


def test_the_plan_lists_the_portal_hosts_rules_it_removes(tmp_path, capsys):
    """0.168.0 SIR-505: a path rule went without a word in the plan."""
    fake = FakeZone()
    files = {"hostname": "example.org", "path": "^/files", "service": "http://files:9000"}
    fake.config["ingress"].insert(0, files)
    assert cutover(fake, rollback=tmp_path / "rb.json") in (0, 1, 2)
    assert "remove: example.org ^/files -> http://files:9000" in capsys.readouterr().out
    assert fake.writes() == []


def test_a_rule_with_only_a_path_stays_on_the_tunnel(tmp_path, capsys):
    """0.168.0 SIR-516: it went, for every name on the tunnel, without a word in the plan."""
    fake = FakeZone()
    files = {"path": "^/files", "service": "http://files:9000"}
    fake.config["ingress"].insert(0, files)
    assert cutover(fake, "--apply", rollback=tmp_path / "rb.json") == 0
    assert "^/files -> http://files:9000" in capsys.readouterr().out
    rules = fake.config["ingress"]
    assert files in rules[:-1] and not rules[-1].get("hostname")


def test_a_cut_off_error_reply_is_a_refusal_like_any_other(monkeypatch):
    """#522: reading it raised past every step that puts the old records back."""

    class CutOff(io.BytesIO):
        def read(self, *_args):
            raise http.client.IncompleteRead(b'{"succ')

    asked = []

    def urlopen(req, timeout):
        asked.append(req.get_method())
        raise urllib.error.HTTPError(req.full_url, 502, "Bad gateway", {}, CutOff())

    monkeypatch.setattr(cf_apply.urllib.request, "urlopen", urlopen)
    status, payload = cf_apply.urllib_transport("GET", "https://api.example.test/x", {}, None)
    assert (status, payload["success"]) == (502, False)
    records = [{"type": "A", "name": "www.example.test", "content": c} for c in ("1", "2")]
    asked.clear()
    cf_apply._put_back(cf_apply.Client(TOKEN), "/zones/z/dns_records", "www", records)
    assert asked == ["POST", "POST"]  # both are tried


@pytest.mark.parametrize("reply", [[], None, {}, {"success": False, "errors": True}])
def test_a_reply_of_another_shape_is_never_taken_for_done(tmp_path, reply):
    """Stand-in SIR-001: the old record was gone and the script said "Applied"."""
    fake = FakeZone()
    before = portal_records(fake)
    lost = []

    def transport(method, url, headers, body):
        if method == "POST" and "/dns_records" in url and not lost:
            lost.append(url)
            return 200, reply
        return fake(method, url, headers, body)

    assert cutover(transport, "--apply", rollback=tmp_path / "rb.json") == 1
    assert lost and portal_records(fake) == before
