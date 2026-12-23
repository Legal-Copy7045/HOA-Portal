"""infra/cloudflare/apply.py (D156, owner 2026-11-30): a dry run only
reads, --apply makes exactly the planned changes, unreadable items name the
token permission they need, and neither the token nor an email address is ever
printed. A fake Cloudflare API: nothing here reaches the network."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("cf_apply", ROOT / "infra/cloudflare/apply.py")
cf_apply = importlib.util.module_from_spec(SPEC)
sys.modules["cf_apply"] = cf_apply
SPEC.loader.exec_module(cf_apply)

TOKEN = "cf-test-token-never-printed"  # nosec B105 - a test value
ZONE, ACCOUNT = "z1", "a1"
EMAILS = ["board.one@example.org", "sysadmin@example.org"]
DEV_APP = {"id": "d1", "domain": "dev.example.org", "session_duration": "336h"}


class FakeCloudflare:
    def __init__(self, *, deny=(), settings=None, dnssec="disabled", apps=None, rules=None):
        self.deny = set(deny)
        self.settings = settings or {
            "always_use_https": "off",
            "min_tls_version": "1.2",
            "automatic_https_rewrites": "on",
            "browser_check": "on",
            "security_level": "medium",
            "ssl": "strict",
        }
        self.dnssec = dnssec
        self.apps = apps if apps is not None else []
        self.rules = rules or {}
        self.fight_mode = False
        self.ai_bots = "disabled"
        self.bot_puts: list[dict] = []
        self.leaked = False
        self.page_shield = False
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method, url, headers, body):
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        path = url.removeprefix(cf_apply.API)
        data = json.loads(body) if body else None
        self.calls.append((method, path, data))
        for prefix in self.deny:
            if path.startswith(prefix) or prefix in path:
                return 403, {"success": False, "errors": [{"code": 10000, "message": "Auth"}]}
        if path.startswith("/zones?name="):
            return 200, {"success": True, "result": [{"id": ZONE, "account": {"id": ACCOUNT}}]}
        if path == f"/zones/{ZONE}/settings":
            rows = [{"id": k, "value": v} for k, v in self.settings.items()]
            return 200, {"success": True, "result": rows}
        if path.startswith(f"/zones/{ZONE}/settings/"):
            key = path.rsplit("/", 1)[1]
            if method == "PATCH":
                self.settings[key] = data["value"]
                return 200, {"success": True, "result": {"id": key, "value": data["value"]}}
            default = {"strict_transport_security": {}, "nosniff": "kept"}
            return 200, {"success": True, "result": {"value": self.settings.get(key, default)}}
        if path == f"/zones/{ZONE}/dnssec":
            if method == "PATCH":
                self.dnssec = "pending"
                return 200, {"success": True, "result": {"status": "pending", "ds": "DS 2371 13 2"}}
            return 200, {"success": True, "result": {"status": self.dnssec}}
        if path.startswith(f"/zones/{ZONE}/dns_records"):
            rows = [
                {
                    "type": "CNAME",
                    "name": "portal.example.org",
                    "content": "abc.cfargotunnel.com",
                    "proxied": True,
                },
                {"type": "A", "name": "dev.example.org", "content": "192.0.2.7", "proxied": True},
                {"type": "A", "name": "www.example.org", "content": "192.0.2.8", "proxied": True},
            ]
            return 200, {"success": True, "result": rows}
        if path == f"/zones/{ZONE}/bot_management":
            if method == "PUT":
                self.bot_puts.append(data)
                self.fight_mode = data.get("fight_mode", self.fight_mode)
                self.ai_bots = data.get("ai_bots_protection", self.ai_bots)
            result = {
                "fight_mode": self.fight_mode,
                "enable_js": False,
                "ai_bots_protection": self.ai_bots,
            }
            return 200, {"success": True, "result": result}
        if path == f"/zones/{ZONE}/page_shield":
            if method == "PUT":
                self.page_shield = data["enabled"]
            return 200, {"success": True, "result": {"enabled": self.page_shield}}
        if path == f"/zones/{ZONE}/leaked-credential-checks":
            if method == "POST":
                self.leaked = data["enabled"]
            return 200, {"success": True, "result": {"enabled": self.leaked}}
        if "/rulesets/phases/" in path:
            phase = path.split("/phases/")[1].split("/")[0]
            if method == "PUT":
                self.rules[phase] = data["rules"]
                return 200, {"success": True, "result": {"rules": data["rules"]}}
            if phase not in self.rules:
                return 404, {"success": False, "errors": [{"code": 10003}]}
            return 200, {"success": True, "result": {"rules": self.rules[phase]}}
        if path.startswith(f"/accounts/{ACCOUNT}/access/apps"):
            if method == "POST":
                self.apps.append({**data, "id": f"app{len(self.apps)}"})
                return 200, {"success": True, "result": data}
            if method == "PUT":
                app_id = path.rsplit("/", 1)[1]
                for app in self.apps:
                    if app["id"] == app_id:
                        app.update(data)
                return 200, {"success": True, "result": data}
            if path.endswith("/policies"):
                app_id = path.split("/apps/")[1].split("/")[0]
                app = next(a for a in self.apps if a["id"] == app_id)
                return 200, {"success": True, "result": app.get("policies", [])}
            return 200, {"success": True, "result": self.apps}
        return 404, {"success": False, "errors": [{"code": 7003}]}

    def writes(self):
        return [(m, p) for m, p, _ in self.calls if m != "GET"]


def run(fake, *extra, emails_file=None, monkeypatch=None):
    args = [
        "--zone",
        "example.org",
        "--portal-host",
        "portal.example.org",
        "--dev-host",
        "dev.example.org",
        *extra,
    ]
    if emails_file:
        args += ["--access-emails-file", str(emails_file)]
    return cf_apply.main(args, transport=fake)


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)


@pytest.fixture
def emails_file(tmp_path):
    path = tmp_path / "emails.txt"
    path.write_text("# board and sysadmins\n" + "\n".join(EMAILS) + "\n")
    return path


def test_a_dry_run_only_reads_and_shows_the_plan(capsys, emails_file):
    fake = FakeCloudflare(
        apps=[{"id": "d1", "domain": "dev.example.org", "session_duration": "336h"}]
    )
    assert run(fake, emails_file=emails_file) == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert "always_use_https: off -> on" in out
    assert "DNSSEC" in out and "disabled -> active" in out
    assert "session 336h -> 24h" in out
    assert "dev.example.org: has an A record" in out  # a published server address
    assert "portal.example.org: proxied tunnel CNAME only" in out
    assert "add: hoa-portal: only GET, HEAD and POST" in out
    assert "Dry run:" in out and "nothing changed" in out


def test_apply_makes_exactly_the_planned_changes_and_then_nothing_is_left(capsys, emails_file):
    fake = FakeCloudflare(
        apps=[{"id": "d1", "domain": "dev.example.org", "session_duration": "336h"}]
    )
    assert run(fake, "--apply", emails_file=emails_file) == 0
    writes = fake.writes()
    assert ("PATCH", f"/zones/{ZONE}/settings/always_use_https") in writes
    assert ("PATCH", f"/zones/{ZONE}/settings/security_header") in writes
    assert ("PATCH", f"/zones/{ZONE}/dnssec") in writes
    phases = {p.split("/phases/")[1].split("/")[0] for m, p in writes if "/phases/" in p}
    assert phases == {
        "http_request_firewall_managed",
        "http_request_firewall_custom",
        "http_ratelimit",
        "http_request_cache_settings",
    }
    assert ("POST", f"/accounts/{ACCOUNT}/access/apps") in writes  # the /ops/ app
    assert ("PUT", f"/accounts/{ACCOUNT}/access/apps/d1") in writes  # dev session
    # Settings the zone already has are not written again.
    assert not any(p.endswith("/settings/min_tls_version") for _m, p in writes)
    # A second run finds nothing left to do.
    fake.calls.clear()
    assert run(fake, "--check", emails_file=emails_file) == 0
    assert fake.writes() == []


def test_the_free_plan_limits_hold():
    policy = json.loads((ROOT / "infra/cloudflare/policy.json").read_text())
    args = cf_apply.parse(
        ["--zone", "z", "--portal-host", "p.example.org", "--country-allow", "US,CA"]
    )
    custom = cf_apply.desired_custom_rules(policy, ["p.example.org"], args.countries)
    assert len(custom) == 4
    whole = cf_apply.desired_custom_rules(
        policy, ["p.example.org"], args.countries, production=True
    )
    assert len(whole) == 5  # the Free plan's most
    rl = cf_apply.desired_rate_limit(policy, ["p.example.org"])
    assert rl["ratelimit"]["period"] == 10 and rl["ratelimit"]["mitigation_timeout"] == 10
    for path in (
        "/accounts/login/",
        "/invite/",
        "/vendor-form/",
        "/sign-in-help/",
        "/pay/",
        "/verify/",
    ):
        assert json.dumps(path) in rl["expression"]
    # The country rule is off unless countries are given.
    assert len(cf_apply.desired_custom_rules(policy, ["p.example.org"], [])) == len(custom) - 1


COUNTRY_PATHS = (
    "/accounts/login/",
    "/accounts/signup/",
    "/accounts/password/reset/",
    "/accounts/2fa/authenticate/",
    "/accounts/2fa/webauthn/login/",
    "/invite/",
    "/account/enroll-code/",
    "/account/phone/code/",
    "/sign-in-help/",
    "/vendor-form/",
    "/pay/",
    "/verify/",
)


def test_the_country_check_is_a_challenge_on_the_sign_in_pages_only():
    """Owner 2026-12-16: visitors outside the allowed countries get a one-click
    browser check on the sign-in, reset, recovery, invitation and registration
    pages and the vendor form (owner chose it); never a block, and no other page."""
    policy = json.loads((ROOT / "infra/cloudflare/policy.json").read_text())
    custom = cf_apply.desired_custom_rules(policy, ["p.example.org"], ["US"])
    (rule,) = [r for r in custom if "ip.geoip.country" in r["expression"]]
    assert rule["action"] == "managed_challenge"
    expr = rule["expression"]
    assert 'not (ip.geoip.country in {"US"})' in expr
    assert '(http.host in {"p.example.org"})' in expr
    for path in COUNTRY_PATHS:
        assert f"starts_with(http.request.uri.path, {json.dumps(path)})" in expr
    assert expr.count("starts_with(") == len(COUNTRY_PATHS)


@pytest.mark.parametrize(
    "path", COUNTRY_PATHS, ids=[p.strip("/").replace("/", "-") for p in COUNTRY_PATHS]
)
def test_each_country_check_path_is_a_real_sign_in_page(path):
    """A renamed sign-in page would silently drop out of the check."""
    from django.urls import Resolver404, resolve

    probe = {"/invite/": "/invite/code/", "/sign-in-help/": "/sign-in-help/"}.get(path, path)
    try:
        resolve(probe)
    except Resolver404:  # pragma: no cover - the failure being guarded
        pytest.fail(f"{path} no longer resolves")


def test_rules_not_made_by_this_tool_are_kept(emails_file):
    theirs = {"description": "someone else's rule", "action": "block", "expression": "true"}
    fake = FakeCloudflare(rules={"http_request_firewall_custom": [dict(theirs, id="r9")]})
    assert run(fake, "--apply", emails_file=emails_file) == 0
    kept = fake.rules["http_request_firewall_custom"]
    assert theirs in [{k: r[k] for k in theirs} for r in kept]
    assert any(r["description"].startswith("hoa-portal:") for r in kept)


def test_unreadable_items_name_the_permission_and_check_says_so(capsys, emails_file):
    fake = FakeCloudflare(deny={"/rulesets/"})
    assert run(fake, "--check", emails_file=emails_file) == 1  # other changes exist too
    out = capsys.readouterr().out
    assert "CAN'T READ] WAF: custom rules  (the token needs: Zone → Zone WAF: Edit)" in out
    assert "Missing token permissions:" in out and "Cache Rules: Edit" in out


def test_apply_stops_at_the_first_error(capsys, emails_file):
    fake = FakeCloudflare(deny={"/dnssec"})
    # DNSSEC unreadable is skipped; make a later write fail instead.
    real = fake.__call__

    def failing(method, url, headers, body):
        if method == "PUT" and "http_ratelimit" in url:
            return 400, {"success": False, "errors": [{"code": 20120, "message": "plan"}]}
        return real(method, url, headers, body)

    assert (
        cf_apply.main(
            [
                "--zone",
                "example.org",
                "--portal-host",
                "portal.example.org",
                "--apply",
                "--access-emails-file",
                str(emails_file),
            ],
            transport=failing,
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "stopped at Rate limit: sign-in steps" in out
    assert not any("cache_settings" in p for _m, p, _d in fake.calls if _m == "PUT")


def test_the_token_and_the_emails_are_never_printed(capsys, emails_file):
    fake = FakeCloudflare()
    run(fake, emails_file=emails_file)
    run(fake, "--apply", emails_file=emails_file)
    out = capsys.readouterr()
    text = out.out + out.err
    assert TOKEN not in text
    for email in EMAILS:
        assert email not in text
    assert "2 allowed email(s)" in text


def test_no_token_no_run(monkeypatch, capsys):
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN")
    assert cf_apply.main(["--zone", "z", "--portal-host", "p"], transport=FakeCloudflare()) == 2


# --- The portal on the apex, www redirected (owner 2026-12-01) -----------------------------


def test_alias_hosts_are_protected_and_redirected_to_the_portal(capsys, emails_file):
    fake = FakeCloudflare(apps=[dict(DEV_APP)])
    assert run(fake, "--alias-host", "www.example.org", emails_file=emails_file) == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert "add: hoa-portal: www to apex" in out
    # DNS is only reported: www still points at another host today.
    assert "www.example.org: points at another host today" in out
    assert "tunnel's public hostname" in out
    assert (
        cf_apply.desired_redirect_rule("portal.example.org", ["www.example.org"])["expression"]
        == 'http.host in {"www.example.org"}'
    )
    # The alias is inside every host expression the tool writes.
    policy = cf_apply.load_policy(cf_apply.parse(["--zone", "z", "--portal-host", "p"]))
    hosts = ["portal.example.org", "www.example.org"]
    assert '"www.example.org"' in cf_apply.desired_rate_limit(policy, hosts)["expression"]
    assert '"www.example.org"' in cf_apply.desired_cache_rule(policy, hosts)["expression"]
    for rule in cf_apply.desired_custom_rules(policy, hosts, []):
        assert '"www.example.org"' in rule["expression"]


def test_the_redirect_is_made_once_and_then_left_alone(capsys, emails_file):
    fake = FakeCloudflare(apps=[dict(DEV_APP)])
    assert run(fake, "--alias-host", "www.example.org", "--apply", emails_file=emails_file) == 0
    redirect = fake.rules["http_request_dynamic_redirect"]
    assert [r["description"] for r in redirect] == ["hoa-portal: www to apex"]
    params = redirect[0]["action_parameters"]["from_value"]
    assert params["status_code"] == 301 and params["preserve_query_string"] is True
    assert "https://portal.example.org" in params["target_url"]["expression"]
    # No DNS record is ever written.
    assert not [p for m, p in fake.writes() if "dns_records" in p]
    capsys.readouterr()
    assert run(fake, "--alias-host", "www.example.org", "--check", emails_file=emails_file) == 0


def test_a_refused_redirect_names_its_permission(capsys, emails_file):
    fake = FakeCloudflare(apps=[dict(DEV_APP)], deny=["http_request_dynamic_redirect"])
    run(fake, "--alias-host", "www.example.org", emails_file=emails_file)
    out = capsys.readouterr().out
    assert "Zone → Single Redirect: Edit" in out


# --- EXP-001 (0.56.0 review): a policy that opens an Access app is drift ----------------


def _applied(emails_file):
    """A fake zone with the plan applied: every item in place."""
    fake = FakeCloudflare(apps=[dict(DEV_APP)])
    assert run(fake, "--apply", emails_file=emails_file) == 0
    assert run(fake, "--check", emails_file=emails_file) == 0
    return fake


def _app(fake, domain):
    return next(a for a in fake.apps if a["domain"] == domain)


OPENERS = [
    ("Bypass", "bypass", [{"everyone": {}}], "bypass"),
    ("Anyone", "non_identity", [{"everyone": {}}], "non_identity"),
    ("Everyone", "allow", [{"everyone": {}}], "everyone"),
    ("Our domain", "allow", [{"email_domain": {"domain": "example.org"}}], "email_domain"),
]


@pytest.mark.parametrize("domain", ["portal.example.org/ops", "dev.example.org"])
@pytest.mark.parametrize(("name", "decision", "include", "said"), OPENERS)
def test_check_reports_a_policy_that_lets_more_than_the_emails_in(
    capsys, emails_file, domain, name, decision, include, said
):
    fake = _applied(emails_file)
    app = _app(fake, domain)
    app["policies"] = [*app["policies"], {"name": name, "decision": decision, "include": include}]
    capsys.readouterr()
    # With the email file and without it (the routine check): both exit 1.
    assert run(fake, "--check", emails_file=emails_file) == 1
    out = capsys.readouterr().out
    assert f"policy '{name}'" in out and said in out
    assert run(fake, "--check") == 1
    out = capsys.readouterr().out
    assert f"policy '{name}'" in out and said in out
    assert "cannot remove that policy without --access-emails-file" in out
    for email in EMAILS:
        assert email not in out


def test_without_the_email_file_policies_are_still_read_and_an_allow_list_is_in_place(
    capsys, emails_file
):
    fake = _applied(emails_file)
    fake.calls.clear()
    assert run(fake, "--check") == 0
    reads = [p for m, p, _d in fake.calls if m == "GET" and p.endswith("/policies")]
    assert len(reads) == 2  # the dev host and /ops/
    # A deny policy never lets anyone in.
    app = _app(fake, "portal.example.org/ops")
    app["policies"] = [
        *app["policies"],
        {"name": "Block", "decision": "deny", "include": [{"everyone": {}}]},
    ]
    assert run(fake, "--check") == 0


def test_apply_with_the_email_file_replaces_an_opening_policy(capsys, emails_file):
    fake = _applied(emails_file)
    app = _app(fake, "portal.example.org/ops")
    app["policies"] = [
        *app["policies"],
        {"name": "Bypass", "decision": "bypass", "include": [{"everyone": {}}]},
    ]
    assert run(fake, "--apply", emails_file=emails_file) == 0
    assert [p["decision"] for p in app["policies"]] == ["allow"]
    assert run(fake, "--check") == 0


def test_a_policy_named_with_an_address_is_shown_by_number(capsys, emails_file):
    fake = _applied(emails_file)
    app = _app(fake, "dev.example.org")
    app["policies"] = [*app["policies"], {"name": EMAILS[0], "decision": "bypass", "include": []}]
    capsys.readouterr()
    assert run(fake, "--check") == 1
    out = capsys.readouterr().out
    assert EMAILS[0] not in out and "policy '#2'" in out


def test_unreadable_policies_are_reported_without_the_email_file(capsys, emails_file):
    fake = _applied(emails_file)
    fake.deny = {"/policies"}
    capsys.readouterr()
    assert run(fake, "--check") == 2
    assert "CAN'T READ] Access:" in capsys.readouterr().out


# --- D-EDGE (0.65.0): the production zone and the test site's /healthz ------------------

TEST_SITE_APP = "028a505c-35bf-4cb0-9ed7-ff737a6f4a96"


def run_production(fake, *extra):
    args = ["--zone", "example.org", "--portal-host", "portal.example.org", "--production"]
    return cf_apply.main([*args, *extra], transport=fake)


def test_production_leaves_bot_fight_mode_alone_and_widens_the_sign_in_rate_limit(capsys):
    # Owner 2026-12-07: Bot Fight Mode stays off (it needs JS detections, whose
    # inline script the portal's CSP blocks); the plan notes it and never writes it.
    fake = FakeCloudflare()
    assert run_production(fake) == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert "Bot Fight Mode (production zone)" in out and "left as it is" in out
    assert run_production(fake, "--apply") == 0
    # Only the AI crawler setting is written; Bot Fight Mode goes back as it was read.
    assert fake.bot_puts == [
        {"ai_bots_protection": "block", "fight_mode": False, "enable_js": False}
    ]
    assert fake.fight_mode is False
    # The managed ruleset is on, and the one rate-limit rule covers every code page.
    managed = fake.rules["http_request_firewall_managed"]
    assert managed[0]["action"] == "execute" and managed[0]["enabled"] is True
    expression = fake.rules["http_ratelimit"][0]["expression"]
    for path in (
        "/accounts/login/",
        "/accounts/2fa/authenticate/",
        "/account/phone/",
        "/invite/",
        "/sign-in-help/",
        "/accounts/reauthenticate/",
        "/accounts/2fa/reauthenticate/",
    ):
        assert json.dumps(path) in expression, path
    fake.calls.clear()
    assert run_production(fake, "--check") == 0


def test_bot_fight_mode_and_the_wider_limit_are_for_the_production_zone_only(capsys):
    fake = FakeCloudflare()
    assert run(fake) == 0
    assert "Bot Fight Mode" not in capsys.readouterr().out
    assert not any("bot_management" in p for _m, p, _d in fake.calls)
    policy = json.loads((ROOT / "infra/cloudflare/policy.json").read_text())
    plain = cf_apply.desired_rate_limit(policy, ["p.example.org"])["expression"]
    assert "/accounts/reauthenticate/" not in plain
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", "--production", "--dev-host", "d"])


def test_an_unreadable_bot_setting_names_its_permission(capsys):
    fake = FakeCloudflare(deny=["/bot_management"])
    assert run_production(fake, "--check") == 1  # other items differ too
    out = capsys.readouterr().out
    assert "[CAN'T READ] Bot Fight Mode (production zone)" in out
    assert "Missing token permissions: Zone → Bot Management: Edit" in out


def test_the_test_sites_healthz_gets_a_bypass_beside_its_known_app(capsys):
    fake = FakeCloudflare(
        apps=[{"id": TEST_SITE_APP, "domain": "dev.example.org", "session_duration": "24h"}]
    )
    assert run(fake, "--healthz-bypass", "dev.example.org") == 0
    assert fake.writes() == []
    assert "dev.example.org/healthz bypassed" in capsys.readouterr().out
    assert run(fake, "--healthz-bypass", "dev.example.org", "--apply") == 0
    made = [a for a in fake.apps if a.get("domain") == "dev.example.org/healthz"]
    assert len(made) == 1
    assert made[0]["policies"] == [
        {"name": "Health check", "decision": "bypass", "include": [{"everyone": {}}]}
    ]
    # The whole site keeps its own application; a second run changes nothing.
    fake.calls.clear()
    assert run(fake, "--healthz-bypass", "dev.example.org", "--apply") == 0
    assert not [w for w in fake.writes() if "healthz" in str(w)]


def test_no_bypass_beside_an_unknown_app_or_on_the_production_zone(capsys):
    fake = FakeCloudflare(apps=[dict(DEV_APP, session_duration="24h")])
    assert run(fake, "--healthz-bypass", "dev.example.org", "--apply") == 1
    assert "REFUSED" in capsys.readouterr().out
    assert fake.writes() == []
    with pytest.raises(SystemExit):
        cf_apply.parse(
            ["--zone", "z", "--portal-host", "p", "--production", "--healthz-bypass", "p"]
        )
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", "--healthz-bypass", "other"])


# --- 0.79.0: a dev host's /static/ past Access for Microsoft Clarity's replays ----------------


def test_a_dev_hosts_static_files_get_a_bypass_beside_its_whole_site_app(capsys):
    fake = FakeCloudflare(apps=[dict(DEV_APP, session_duration="24h")])
    assert run(fake, "--static-bypass", "dev.example.org") == 0
    assert fake.writes() == []
    out = capsys.readouterr().out
    assert "[CHANGE    ] Access: dev.example.org/static bypassed (styling files)" in out
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 0
    made = [a for a in fake.apps if a.get("domain") == "dev.example.org/static"]
    assert len(made) == 1
    assert made[0]["policies"] == [
        {"name": "Styling files", "decision": "bypass", "include": [{"everyone": {}}]}
    ]
    # The whole site keeps its own application, untouched.
    site = next(a for a in fake.apps if a["domain"] == "dev.example.org")
    assert "policies" not in site
    # Idempotent: a second run shows OK and writes nothing for it.
    fake.calls.clear()
    capsys.readouterr()
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 0
    assert not [w for w in fake.writes() if "static" in str(w)]
    assert "[OK        ] Access: dev.example.org/static bypassed (styling files)" in (
        capsys.readouterr().out
    )


def test_the_static_bypass_works_for_any_protected_dev_host_not_only_the_test_site():
    """Unlike /healthz it is not tied to the test site's known app id."""
    fake = FakeCloudflare(apps=[{"id": "other-id", "domain": "dev.example.org"}])
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 0
    assert [a for a in fake.apps if a.get("domain") == "dev.example.org/static"]


def test_a_static_app_that_is_not_one_bypass_is_put_back(capsys):
    fake = FakeCloudflare(
        apps=[
            dict(DEV_APP),
            {
                "id": "s1",
                "domain": "dev.example.org/static",
                "policies": [{"name": "x", "decision": "allow", "include": [{"everyone": {}}]}],
            },
        ]
    )
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 0
    static = next(a for a in fake.apps if a["id"] == "s1")
    assert [p["decision"] for p in static["policies"]] == ["bypass"]


def test_no_static_bypass_on_a_host_without_a_whole_site_app(capsys):
    fake = FakeCloudflare(apps=[])
    assert run(fake, "--static-bypass", "dev.example.org", "--apply") == 1
    out = capsys.readouterr().out
    assert "[REFUSED   ] Access: dev.example.org/static" in out
    assert not [w for w in fake.writes() if "static" in str(w)]


def test_the_static_bypass_is_never_for_production_or_a_host_not_given_as_dev():
    with pytest.raises(SystemExit):
        cf_apply.parse(
            ["--zone", "z", "--portal-host", "p", "--production", "--static-bypass", "p"]
        )
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", "--static-bypass", "p"])
    with pytest.raises(SystemExit):
        cf_apply.parse(
            ["--zone", "z", "--portal-host", "p", "--dev-host", "d", "--static-bypass", "other"]
        )


def test_the_static_bypass_is_not_drift_for_the_email_list_check(emails_file):
    fake = FakeCloudflare()
    assert run(fake, "--apply", emails_file=emails_file) == 0
    assert run(fake, "--static-bypass", "dev.example.org", "--apply", emails_file=emails_file) == 0
    assert [a for a in fake.apps if a.get("domain") == "dev.example.org/static"]
    # The drift check reads the whole-site and /ops/ apps only: the bypass is not drift.
    assert run(fake, "--check", emails_file=emails_file) == 0
    assert run(fake, "--static-bypass", "dev.example.org", "--check", emails_file=emails_file) == 0


@pytest.mark.parametrize(
    "extra",
    [
        ["--dev-host", "p", "--static-bypass", "p"],
        ["--alias-host", "a", "--dev-host", "a", "--static-bypass", "a"],
        ["--dev-host", "p", "--healthz-bypass", "p"],
        ["--dev-host", "p"],
    ],
    ids=["static-on-portal", "static-on-alias", "healthz-on-portal", "portal-as-dev"],
)
def test_the_portal_host_and_its_aliases_are_never_a_dev_host_or_a_bypass(extra):
    """0.79.0 review R-4: refused by host name, not only by --production."""
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", *extra])


# --- Edge HSTS (owner 2026-12-16, 0.117): Cloudflare's own answers carry HSTS too ---------


def test_edge_hsts_is_turned_on_for_a_year_without_subdomains_and_keeps_other_headers():
    fake = FakeCloudflare()
    item = cf_apply.edge_hsts_item(
        cf_apply.Client(TOKEN, transport=fake),
        ZONE,
        {"enabled": True, "max_age": 31536000, "include_subdomains": False, "preload": False},
    )
    assert item.status == "change"
    item.apply()
    sent = fake.settings["security_header"]
    assert sent["strict_transport_security"] == {
        "enabled": True,
        "max_age": 31536000,
        "include_subdomains": False,
        "preload": False,
    }
    assert sent["nosniff"] == "kept"  # fields the plan does not name are left alone
    # Once on, the next look finds nothing to change.
    again = cf_apply.edge_hsts_item(
        cf_apply.Client(TOKEN, transport=fake), ZONE, sent["strict_transport_security"]
    )
    assert again.status == "ok" and again.apply is None


class HstsReadFails(FakeCloudflare):
    def __call__(self, method, url, headers, body):
        if method == "GET" and url.endswith("/settings/security_header"):
            return 500, {"success": False, "errors": [{"code": 1000, "message": "server"}]}
        return super().__call__(method, url, headers, body)


@pytest.mark.parametrize("mode", ["--check", "--apply"])
def test_a_failed_hsts_read_stops_the_run_instead_of_passing(mode):
    """A read error other than a missing permission must not let --check or
    --apply report success while the edge's HSTS is unknown (0.117 PR review)."""
    fake = HstsReadFails()
    with pytest.raises(cf_apply.ApiError):
        run(fake, mode)
    assert fake.writes() == []


def test_a_denied_hsts_read_is_shown_as_unreadable_and_check_fails(capsys):
    fake = FakeCloudflare(deny=["/settings/security_header"])
    assert run(fake, "--check") != 0
    assert "HSTS at the edge" in capsys.readouterr().out


def test_the_policy_asks_for_edge_hsts_without_subdomains_or_preload():
    import json
    from pathlib import Path

    policy = json.loads((Path(cf_apply.__file__).parent / "policy.json").read_text())
    hsts = policy["edge_hsts"]
    assert hsts["enabled"] is True and hsts["max_age"] >= 31536000
    # Subdomains or preload would lock every name under the zone to HTTPS for a year.
    assert hsts["include_subdomains"] is False and hsts["preload"] is False


# --- 0.119.0 (owner 2026-12-16): production on the apex, the old address redirected -------

APEX_RUN = [
    "--zone",
    "example.org",
    "--portal-host",
    "example.org",
    "--alias-host",
    "www.example.org",
    "--old-host",
    "prod.example.org",
    "--challenge-host",
    "dev.example.org",
    "--country-allow",
    "US",
    "--production",
]


def _rule(fake, phase, description):
    (rule,) = [r for r in fake.rules[phase] if r["description"] == description]
    return rule


def test_the_apex_run_matches_the_live_zone_and_then_finds_no_drift(capsys):
    """The run that describes oakcreekhoa.com since the move: the hosts each rule names
    are the ones set by hand on 2026-12-16, so --check after it shows nothing to do."""
    fake = FakeCloudflare()
    assert cf_apply.main([*APEX_RUN, "--apply"], transport=fake) == 0
    custom = "http_request_firewall_custom"
    methods = _rule(fake, custom, "hoa-portal: only GET, HEAD and POST")["expression"]
    assert methods.startswith('(http.host in {"example.org" "www.example.org" "prod.example.org"})')
    probes = _rule(fake, custom, "hoa-portal: probes for other software")["expression"]
    assert 'ends_with(lower(http.request.uri.path), ".php")' in probes
    assert '"prod.example.org"' in probes and '"dev.example.org"' not in probes
    country = _rule(
        fake, custom, "hoa-portal: challenge sign-in pages outside the allowed countries"
    )
    assert country["expression"].startswith(
        '(http.host in {"example.org" "www.example.org" "dev.example.org" "prod.example.org"})'
    )
    leaked = _rule(fake, custom, "hoa-portal: challenge sign-ins with a leaked password")
    assert leaked["action"] == "managed_challenge"
    assert leaked["expression"] == (
        '(http.host in {"example.org" "www.example.org"}) '
        "and cf.waf.credential_check.password_leaked"
    )
    assert len(fake.rules[custom]) == 5  # Free plan: at most 5
    # The Claude connector's two rules, as made by hand on 2026-12-21 (#469).
    (*_rest, connector) = fake.rules[custom]
    assert connector["description"] == "hoa-portal: Claude connector only from Anthropic"
    assert connector["action"] == "block"
    assert connector["expression"] == (
        '(http.host eq "example.org") and '
        '(http.request.uri.path in {"/mcp" "/oauth/token" "/oauth/revoke"}) and '
        "not (ip.src in {160.79.104.0/21 153.61.208.0/20})"
    )
    (config,) = fake.rules["http_config_settings"]
    assert config["action"] == "set_config" and config["action_parameters"] == {"bic": False}
    assert config["expression"] == (
        '(http.host eq "example.org") and '
        '(http.request.uri.path in {"/mcp" "/oauth/token" "/oauth/revoke"} or '
        'starts_with(http.request.uri.path, "/.well-known/oauth-"))'
    )
    assert fake.leaked is True
    assert fake.ai_bots == "block" and fake.fight_mode is False
    # The rate limit and the cache rule stay on the portal and its alias only.
    for phase in ("http_ratelimit", "http_request_cache_settings"):
        assert fake.rules[phase][0]["expression"].startswith(
            '(http.host in {"example.org" "www.example.org"})'
        )
    redirects = fake.rules["http_request_dynamic_redirect"]
    assert [r["description"] for r in redirects] == [
        "hoa-portal: old prod address to apex",
        "hoa-portal: www to apex",
    ]
    old = redirects[0]
    assert old["expression"] == 'http.host eq "prod.example.org"'
    to = old["action_parameters"]["from_value"]
    assert to["status_code"] == 301 and to["preserve_query_string"] is True
    assert to["target_url"]["expression"] == 'concat("https://example.org", http.request.uri.path)'
    capsys.readouterr()
    fake.calls.clear()
    assert cf_apply.main([*APEX_RUN, "--check"], transport=fake) == 0
    assert fake.writes() == []


def test_ssl_is_strict_by_default_and_full_only_when_asked(capsys):
    fake = FakeCloudflare()
    fake.settings["ssl"] = "full"
    assert run(fake) == 0
    assert "ssl: full -> strict" in capsys.readouterr().out
    fake = FakeCloudflare()
    assert run(fake, "--ssl-full") == 0
    assert "ssl: strict -> full" in capsys.readouterr().out
    assert fake.writes() == []


def test_leaked_password_detection_is_turned_on_once(capsys):
    fake = FakeCloudflare()
    assert run(fake) == 0
    assert "[CHANGE    ] Leaked password detection" in capsys.readouterr().out
    item = cf_apply.leaked_credentials_item(cf_apply.Client(TOKEN, transport=fake), ZONE)
    item.apply()
    assert fake.leaked is True
    again = cf_apply.leaked_credentials_item(cf_apply.Client(TOKEN, transport=fake), ZONE)
    assert again.status == "ok" and again.apply is None
    denied = FakeCloudflare(deny=["/leaked-credential-checks"])
    item = cf_apply.leaked_credentials_item(cf_apply.Client(TOKEN, transport=denied), ZONE)
    assert item.status == "unreadable" and item.permission == cf_apply.PERM_WAF


def test_ai_crawlers_are_for_the_production_zone_only(capsys):
    fake = FakeCloudflare()
    assert run(fake, "--apply") == 0
    assert fake.bot_puts == []
    assert "AI crawlers" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra",
    [
        ["--old-host", "p"],
        ["--alias-host", "w", "--old-host", "w"],
        ["--old-host", "o", "--dev-host", "o"],
        ["--old-host", "o", "--challenge-host", "o"],
        ["--challenge-host", "p"],
        ["--old-host", "o", "--cutover", "--tunnel", "t"],
    ],
    ids=[
        "old-is-portal",
        "old-is-alias",
        "old-is-dev",
        "old-is-challenge",
        "challenge-is-portal",
        "old-in-cutover",
    ],
)
def test_an_old_host_only_redirects(extra):
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", *extra])


def test_several_old_hosts_share_one_redirect():
    policy = json.loads((ROOT / "infra/cloudflare/policy.json").read_text())
    rule = cf_apply.desired_old_host_rule(policy, "example.org", ["a.example.org", "b.example.org"])
    assert rule["expression"] == 'http.host in {"a.example.org" "b.example.org"}'


def test_script_monitoring_is_turned_on_once_and_only_reports():
    fake = FakeCloudflare()
    assert run(fake, "--apply") == 0
    assert fake.page_shield is True
    assert ("PUT", f"/zones/{ZONE}/page_shield") in fake.writes()
    again = cf_apply.script_monitor_item(cf_apply.Client(TOKEN, transport=fake), ZONE)
    assert again.status == "ok" and again.apply is None
    denied = FakeCloudflare(deny=["/page_shield"])
    item = cf_apply.script_monitor_item(cf_apply.Client(TOKEN, transport=denied), ZONE)
    assert item.status == "unreadable" and item.permission == cf_apply.PERM_PAGE_SHIELD


@pytest.mark.django_db
def test_the_portal_sends_no_report_only_policy_for_the_edge_to_clash_with(client):
    """Page Shield adds Content-Security-Policy-Report-Only at the edge; the portal's own
    policy is the enforcing header only."""
    response = client.get("/accounts/login/")
    assert "Content-Security-Policy" in response.headers
    assert "Content-Security-Policy-Report-Only" not in response.headers


def test_the_ai_crawler_put_sends_every_other_setting_back_as_read():
    """0.119.0 review BUG-003: the PUT replaces the configuration, so the settings it
    does not mean to change go back exactly as they were read."""
    current = {
        "fight_mode": False,
        "enable_js": False,
        "is_robots_txt_managed": True,
        "crawler_protection": "enabled",
        "ai_bots_protection": "disabled",
        "using_latest_model": True,  # read-only: never sent
    }
    sent = []

    def transport(method, url, headers, body):
        if method == "PUT":
            sent.append(json.loads(body))
        return 200, {"success": True, "result": current}

    item = cf_apply.ai_bots_item(cf_apply.Client(TOKEN, transport=transport), ZONE, "block")
    item.apply()
    assert sent == [
        {
            "ai_bots_protection": "block",
            "fight_mode": False,
            "enable_js": False,
            "is_robots_txt_managed": True,
            "crawler_protection": "enabled",
        }
    ]


def test_a_challenge_host_needs_the_country_check():
    """Review BUG-004: it only joins the country rule, so alone it would do nothing."""
    with pytest.raises(SystemExit):
        cf_apply.parse(["--zone", "z", "--portal-host", "p", "--challenge-host", "d"])
    args = cf_apply.parse(
        ["--zone", "z", "--portal-host", "p", "--challenge-host", "d", "--country-allow", "US"]
    )
    assert args.challenge_host == ["d"]


def test_an_apply_with_an_unreadable_item_does_not_end_as_success(capsys):
    """A token without Page Shield (or any other permission) must not let --apply
    report success while a control went unchecked (0.119 PR review, Aikido)."""
    fake = FakeCloudflare(deny=["/page_shield"])
    assert run(fake, "--apply") == 2
    out = capsys.readouterr().out
    assert "Zone → Page Shield: Edit" in out and "not fully in line" in out


def test_the_manual_lists_every_permission_the_plan_can_ask_for():
    from pathlib import Path

    manual = (Path(__file__).resolve().parents[2] / "docs/manual/sysadmin-setup.md").read_text()
    perms = {v for k, v in vars(cf_apply).items() if k.startswith("PERM_")}
    for perm in perms:
        base = perm.split(" (")[0].replace("DNS: Read", "DNS: Edit")
        assert base in manual, perm


def test_no_other_run_removes_the_connectors_rules(capsys):
    """#469: they start with the tool's own prefix, so a run that doesn't make
    them would have deleted them. The production run finds nothing to change."""
    fake = FakeCloudflare()
    assert cf_apply.main([*APEX_RUN, "--apply"], transport=fake) == 0
    fake.calls.clear()
    assert cf_apply.main([*APEX_RUN, "--check"], transport=fake) == 0
    assert fake.writes() == []
    other = [a for a in APEX_RUN if a != "--production"]
    capsys.readouterr()
    assert cf_apply.main([*other, "--apply"], transport=fake) == 0
    said = capsys.readouterr().out
    assert "remove: hoa-portal: Claude connector" not in said
    assert f"left alone: {CONNECTOR} (made by the production run)" in said
    assert _rule(fake, "http_request_firewall_custom", CONNECTOR)["action"] == "block"
    assert len(fake.rules["http_config_settings"]) == 1
    # It stays last, where the production run writes it (stand-in SIR-4508).
    assert fake.rules["http_request_firewall_custom"][-1]["description"] == CONNECTOR


def test_a_change_of_order_alone_is_said(capsys):
    """Stand-in SIR-4508: never "CHANGE" with no line saying what differs."""
    fake = FakeCloudflare()
    assert cf_apply.main([*APEX_RUN, "--apply"], transport=fake) == 0
    fake.rules["http_request_firewall_custom"].reverse()
    capsys.readouterr()
    assert cf_apply.main([*APEX_RUN, "--check"], transport=fake) == 1
    assert "order changed" in capsys.readouterr().out


CONNECTOR = "hoa-portal: Claude connector only from Anthropic"
