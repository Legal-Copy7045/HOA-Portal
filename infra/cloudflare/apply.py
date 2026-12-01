#!/usr/bin/env python3
"""The portal's Cloudflare edge, as a plan you read before anything changes
(D-CLOUDFLARE, owner 2026-11-30).

    python3 infra/cloudflare/apply.py --zone oakcreekhoa.com \
        --portal-host portal.oakcreekhoa.com --dev-host portal-dev.oakcreekhoa.com
    ... --apply                         # make exactly the changes the plan shows
    ... --check                         # exit 1 when the live zone differs, 2 when unreadable
    ... --access-emails-file emails.txt # one address a line: who may open /ops/

Dry run by default: it only reads, then prints item by item what it would
change and what it could not read (with the token permission that item needs).
``--apply`` makes only the shown changes, one item at a time, and stops at the
first error. The token comes from CLOUDFLARE_API_TOKEN and is never printed;
email addresses are never printed either, only how many. Standard library only.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

API = "https://api.cloudflare.com/client/v4"
POLICY = Path(__file__).with_name("policy.json")
PREFIX = "hoa-portal:"

# Cloudflare's names for the API token permissions each item needs.
PERM_SETTINGS = "Zone → Zone Settings: Edit"
PERM_DNSSEC = "Zone → DNS: Edit (DNSSEC)"
PERM_DNS_READ = "Zone → DNS: Read"
PERM_WAF = "Zone → Zone WAF: Edit"
PERM_CACHE = "Zone → Cache Rules: Edit"
# The dashboard label (older tokens call it "Dynamic URL Redirects"); not checked against
# Cloudflare's docs from here (their site was not reachable when this was written).
PERM_REDIRECT = "Zone → Single Redirect: Edit"
PERM_ACCESS = "Account → Access: Apps and Policies: Edit"
PERM_ZONE_READ = "Zone → Zone: Read"


class ApiError(Exception):
    def __init__(self, status: int, codes: list[int], message: str = ""):
        super().__init__(f"HTTP {status} {codes} {message}".strip())
        self.status, self.codes, self.message = status, codes, message

    @property
    def denied(self) -> bool:
        return self.status in (401, 403) or 10000 in self.codes or 9109 in self.codes

    @property
    def missing(self) -> bool:
        return self.status == 404


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None):
    """(status, parsed JSON). The only function that touches the network."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc)
        except ValueError:
            return exc.code, {"success": False, "errors": []}


class Client:
    def __init__(self, token: str, transport=urllib_transport):
        self._headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self._transport = transport
        self.writes: list[tuple[str, str]] = []

    def call(self, method: str, path: str, body=None):
        if not path.startswith("/"):
            raise ValueError("path")
        data = None if body is None else json.dumps(body).encode()
        status, payload = self._transport(method, API + path, self._headers, data)
        payload = payload or {}
        if status >= 400 or not payload.get("success", status < 400):
            errors = payload.get("errors") or []
            raise ApiError(
                status,
                [e.get("code") for e in errors if isinstance(e, dict)],
                "; ".join(str(e.get("message", "")) for e in errors if isinstance(e, dict))[:200],
            )
        if method != "GET":
            self.writes.append((method, path))
        return payload.get("result")

    def get(self, path):
        return self.call("GET", path)


@dataclass
class Item:
    name: str
    permission: str
    status: str = "ok"  # ok | change | unreadable | note | needs-input
    lines: list[str] = field(default_factory=list)
    apply: object = None  # a callable that makes the change

    def show(self) -> str:
        mark = {
            "ok": "OK        ",
            "change": "CHANGE    ",
            "unreadable": "CAN'T READ",
            "note": "NOTE      ",
            "needs-input": "NEEDS     ",
        }[self.status]
        head = f"[{mark}] {self.name}"
        if self.status == "unreadable":
            head += f"  (the token needs: {self.permission})"
        return "\n".join([head, *[f"             {line}" for line in self.lines]])


# --- The plan ---------------------------------------------------------------------------


def host_expr(hosts: list[str]) -> str:
    return "http.host in {" + " ".join(json.dumps(h) for h in hosts) + "}"


def load_policy(args) -> dict:
    policy = json.loads(POLICY.read_text())
    if args.ssl_strict:
        policy["zone_settings"]["ssl"] = "strict"
    if args.security_high:
        policy["zone_settings"]["security_level"] = "high"
    return policy


def desired_custom_rules(policy: dict, hosts: list[str], countries: list[str]) -> list[dict]:
    rules = []
    for rule in policy["custom_rules"]:
        if rule.get("optional") and not countries:
            continue
        expr = rule["expression"].replace("{hosts}", host_expr(hosts))
        expr = expr.replace("{{countries}}", "{" + " ".join(json.dumps(c) for c in countries) + "}")
        rules.append(
            {
                "description": rule["description"],
                "action": rule["action"],
                "expression": expr,
                "enabled": True,
            }
        )
    return rules


def desired_rate_limit(policy: dict, hosts: list[str]) -> dict:
    rl = policy["rate_limit"]
    paths = " or ".join(f"starts_with(http.request.uri.path, {json.dumps(p)})" for p in rl["paths"])
    return {
        "description": rl["description"],
        "action": rl["action"],
        "expression": f"({host_expr(hosts)}) and ({paths})",
        "enabled": True,
        "ratelimit": {
            "characteristics": ["cf.colo.id", "ip.src"],
            "period": rl["period"],
            "requests_per_period": rl["requests_per_period"],
            "mitigation_timeout": rl["mitigation_timeout"],
        },
    }


def desired_cache_rule(policy: dict, hosts: list[str]) -> dict:
    return {
        "description": policy["cache_rule"]["description"],
        "action": "set_cache_settings",
        "action_parameters": {"cache": False},
        "expression": (
            f'({host_expr(hosts)}) and not starts_with(http.request.uri.path, "/static/")'
        ),
        "enabled": True,
    }


def desired_redirect_rule(portal_host: str, aliases: list[str]) -> dict:
    """The alias hosts (www) answer with a permanent redirect to the portal host,
    same path, query string kept (owner 2026-12-01: the portal on the apex)."""
    return {
        "description": f"{PREFIX} www to apex",
        "action": "redirect",
        "action_parameters": {
            "from_value": {
                "status_code": 301,
                "target_url": {
                    "expression": f'concat("https://{portal_host}", http.request.uri.path)'
                },
                "preserve_query_string": True,
            }
        },
        "expression": host_expr(aliases),
        "enabled": True,
    }


def _comparable(rule: dict) -> dict:
    keep = ("description", "action", "expression", "enabled", "ratelimit", "action_parameters")
    out = {k: rule.get(k) for k in keep if rule.get(k) is not None}
    if "ratelimit" in out:
        out["ratelimit"] = {
            k: out["ratelimit"].get(k)
            for k in ("characteristics", "period", "requests_per_period", "mitigation_timeout")
        }
    if "action_parameters" in out and rule.get("action") == "execute":
        out["action_parameters"] = {"id": out["action_parameters"].get("id")}
    return out


def ruleset_item(cf, zone_id, name, phase, permission, wanted: list[dict]) -> Item:
    """One phase's entry point: our rules (description "hoa-portal: ...") are made to
    match ``wanted``; anyone else's rules in the phase are kept as they are."""
    item = Item(name, permission)
    path = f"/zones/{zone_id}/rulesets/phases/{phase}/entrypoint"
    try:
        current = cf.get(path) or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        if not exc.missing:
            raise
        current = {}
    rules = current.get("rules") or []
    ours = [r for r in rules if str(r.get("description", "")).startswith(PREFIX)]
    others = [r for r in rules if not str(r.get("description", "")).startswith(PREFIX)]
    if phase == "http_request_firewall_managed":
        ours = [r for r in rules if r.get("action") == "execute"]
        others = [r for r in rules if r.get("action") != "execute"]
    have = [_comparable(r) for r in ours]
    want = [_comparable(r) for r in wanted]
    if have == want:
        item.lines.append(f"{len(want)} rule(s) as wanted")
        return item
    item.status = "change"
    have_desc = {r.get("description") for r in have}
    want_desc = {r.get("description") for r in want}
    for d in sorted(want_desc - have_desc):
        item.lines.append(f"add: {d}")
    for d in sorted(have_desc - want_desc):
        item.lines.append(f"remove: {d}")
    for d in sorted(have_desc & want_desc):
        if [r for r in have if r.get("description") == d] != [
            r for r in want if r.get("description") == d
        ]:
            item.lines.append(f"update: {d}")
    if others:
        item.lines.append(f"kept unchanged: {len(others)} rule(s) not made by this tool")

    def apply():
        keep = [
            {k: v for k, v in r.items() if k not in ("id", "version", "last_updated", "ref")}
            for r in others
        ]
        cf.call("PUT", path, {"rules": keep + copy.deepcopy(wanted)})

    item.apply = apply
    return item


def settings_item(cf, zone_id, wanted: dict) -> Item:
    item = Item("Zone settings", PERM_SETTINGS)
    try:
        rows = cf.get(f"/zones/{zone_id}/settings") or []
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    have = {r["id"]: r.get("value") for r in rows if isinstance(r, dict)}
    todo = {k: v for k, v in wanted.items() if have.get(k) != v}
    if not todo:
        item.lines.append(", ".join(f"{k}={v}" for k, v in wanted.items()))
        return item
    item.status = "change"
    item.lines += [f"{k}: {have.get(k)} -> {v}" for k, v in todo.items()]

    def apply():
        for key, value in todo.items():
            cf.call("PATCH", f"/zones/{zone_id}/settings/{key}", {"value": value})

    item.apply = apply
    return item


def edge_hsts_item(cf, zone_id) -> Item:
    item = Item("HSTS at the edge (stays off; the portal sends its own)", PERM_SETTINGS)
    try:
        value = cf.get(f"/zones/{zone_id}/settings/security_header") or {}
    except ApiError as exc:
        item.status = "unreadable" if exc.denied else "note"
        return item
    sts = ((value.get("value") or {}).get("strict_transport_security")) or {}
    if sts.get("enabled"):
        item.status = "note"
        item.lines.append(
            "edge HSTS is on for the whole zone: check every proxied host is HTTPS-only "
            "(this tool does not turn it off)"
        )
    else:
        item.lines.append("off")
    return item


def dnssec_item(cf, zone_id) -> Item:
    item = Item("DNSSEC", PERM_DNSSEC)
    try:
        current = cf.get(f"/zones/{zone_id}/dnssec") or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    status = current.get("status")
    if status in ("active", "pending"):
        item.lines.append(status)
        if current.get("ds"):
            item.lines.append(f"DS record for the registrar: {current['ds']}")
        return item
    item.status = "change"
    item.lines.append(f"{status} -> active")
    item.lines.append(
        "then add the DS record Cloudflare shows to the domain's registrar "
        "(Cloudflare does it itself when it is the registrar)"
    )

    def apply():
        result = cf.call("PATCH", f"/zones/{zone_id}/dnssec", {"status": "active"}) or {}
        if result.get("ds"):
            print(f"  DS record for the registrar: {result['ds']}")

    item.apply = apply
    return item


def dns_item(cf, zone_id, hosts: list[str], production: tuple[str, ...] = ()) -> Item:
    item = Item("DNS for the portal hosts (checked, never changed)", PERM_DNS_READ)
    try:
        records = cf.get(f"/zones/{zone_id}/dns_records?per_page=500") or []
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    for host in hosts:
        mine = [r for r in records if r.get("name") == host]
        tunnel = [
            r
            for r in mine
            if r.get("type") == "CNAME" and str(r.get("content", "")).endswith(".cfargotunnel.com")
        ]
        exposed = [r for r in mine if r.get("type") in ("A", "AAAA")]
        if exposed and host in production:
            item.status = "note"
            item.lines.append(
                f"{host}: points at another host today; at deployment replace it with the "
                "tunnel's public hostname (Cloudflare flattens the apex CNAME)"
            )
        elif exposed:
            item.status = "note"
            item.lines.append(
                f"{host}: has an {exposed[0]['type']} record — publishes a server address; "
                "replace it with the tunnel's CNAME"
            )
        elif not tunnel:
            item.status = "note"
            item.lines.append(
                f"{host}: no tunnel CNAME yet (add the public hostname on the tunnel)"
            )
        elif not all(r.get("proxied") for r in tunnel):
            item.status = "note"
            item.lines.append(f"{host}: tunnel CNAME is not proxied")
        else:
            item.lines.append(f"{host}: proxied tunnel CNAME only")
    return item


def access_items(cf, account_id, args, policy) -> list[Item]:
    a = policy["access"]
    items: list[Item] = []
    try:
        apps = cf.get(f"/accounts/{account_id}/access/apps?per_page=500") or []
    except ApiError as exc:
        if exc.denied:
            return [Item("Cloudflare Access", PERM_ACCESS, status="unreadable")]
        raise
    by_domain = {str(x.get("domain", "")).rstrip("/"): x for x in apps}
    emails = args.emails

    def app_item(name: str, domain: str, session: str, *, needs_emails: bool) -> Item:
        item = Item(name, PERM_ACCESS)
        app = by_domain.get(domain)
        body = {
            "name": f"HOA portal: {domain}",
            "domain": domain,
            "type": "self_hosted",
            "session_duration": session,
            "app_launcher_visible": False,
        }
        if emails:
            body["policies"] = [
                {
                    "name": "Board and sysadmins",
                    "decision": "allow",
                    "include": [{"email": {"email": e}} for e in emails],
                }
            ]
        if app is None:
            if not emails:
                item.status = "needs-input"
                item.lines.append(
                    "no Access app yet; give --access-emails-file to create it (who may open it)"
                )
                return item
            item.status = "change"
            item.lines.append(f"create, {len(emails)} allowed email(s), session {session}")

            def apply_create():
                cf.call("POST", f"/accounts/{account_id}/access/apps", body)

            item.apply = apply_create
            return item
        changes = []
        if app.get("session_duration") != session:
            changes.append(f"session {app.get('session_duration')} -> {session}")
        if emails:
            try:
                pols = cf.get(f"/accounts/{account_id}/access/apps/{app['id']}/policies") or []
            except ApiError as exc:
                if exc.denied:
                    item.status = "unreadable"
                    return item
                raise
            have = sorted(
                str((rule.get("email") or {}).get("email", "")).lower()
                for p in pols
                for rule in (p.get("include") or [])
                if isinstance(rule, dict) and rule.get("email")
            )
            if have != sorted(e.lower() for e in emails):
                changes.append(f"allowed emails: {len(have)} -> {len(emails)}")
        if not changes:
            item.lines.append(f"in place, session {session}")
            return item
        item.status = "change"
        item.lines += changes
        if needs_emails and not emails:
            item.lines.append("(the email list is kept as it is: no --access-emails-file given)")

        def apply_update():
            update = {k: v for k, v in body.items() if k != "policies"} if not emails else body
            cf.call("PUT", f"/accounts/{account_id}/access/apps/{app['id']}", update)

        item.apply = apply_update
        return item

    for host in args.dev_host:
        items.append(
            app_item(f"Access: whole site {host}", host, a["dev_session"], needs_emails=False)
        )
    for path in a["admin_paths"]:
        domain = f"{args.portal_host}/{path}"
        items.append(app_item(f"Access: {domain}/*", domain, a["admin_session"], needs_emails=True))
    return items


def build_plan(cf: Client, args) -> list[Item]:
    policy = load_policy(args)
    try:
        zones = cf.get(f"/zones?name={args.zone}") or []
    except ApiError as exc:
        if exc.denied:
            return [Item(f"Zone {args.zone}", PERM_ZONE_READ, status="unreadable")]
        raise
    if not zones:
        return [Item(f"Zone {args.zone}", PERM_ZONE_READ, status="note", lines=["not found"])]
    zone_id, account_id = zones[0]["id"], zones[0]["account"]["id"]
    hosts = [args.portal_host, *args.alias_host, *args.dev_host]
    plan = [
        settings_item(cf, zone_id, policy["zone_settings"]),
        edge_hsts_item(cf, zone_id),
        dnssec_item(cf, zone_id),
        dns_item(cf, zone_id, hosts, (args.portal_host, *args.alias_host)),
        ruleset_item(
            cf,
            zone_id,
            "WAF: Cloudflare Free Managed Ruleset",
            "http_request_firewall_managed",
            PERM_WAF,
            [
                {
                    "description": policy["managed_ruleset"]["name"],
                    "action": "execute",
                    "action_parameters": {"id": policy["managed_ruleset"]["id"]},
                    "expression": "true",
                    "enabled": True,
                }
            ],
        ),
        ruleset_item(
            cf,
            zone_id,
            "WAF: custom rules",
            "http_request_firewall_custom",
            PERM_WAF,
            desired_custom_rules(policy, hosts, args.countries),
        ),
        ruleset_item(
            cf,
            zone_id,
            "Rate limit: sign-in steps",
            "http_ratelimit",
            PERM_WAF,
            [desired_rate_limit(policy, hosts)],
        ),
        ruleset_item(
            cf,
            zone_id,
            "Cache: never cache pages, only /static/",
            "http_request_cache_settings",
            PERM_CACHE,
            [desired_cache_rule(policy, hosts)],
        ),
    ]
    if args.alias_host:
        plan.append(
            ruleset_item(
                cf,
                zone_id,
                "Redirect: " + ", ".join(args.alias_host) + f" to {args.portal_host}",
                "http_request_dynamic_redirect",
                PERM_REDIRECT,
                [desired_redirect_rule(args.portal_host, args.alias_host)],
            )
        )
    plan += access_items(cf, account_id, args, policy)
    return plan


# --- Command line -----------------------------------------------------------------------


def read_emails(path: str | None) -> list[str]:
    if not path:
        return []
    lines = Path(path).read_text().splitlines()
    emails = [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    bad = [e for e in emails if "@" not in e or " " in e]
    if bad:
        raise SystemExit(f"{len(bad)} line(s) in the email file are not addresses")
    return sorted(set(emails))


def parse(argv):
    p = argparse.ArgumentParser(description="Plan or apply the portal's Cloudflare edge.")
    p.add_argument("--zone", required=True)
    p.add_argument("--portal-host", required=True)
    p.add_argument(
        "--alias-host",
        action="append",
        default=[],
        help="e.g. www.example.org: protected like the portal and redirected to it",
    )
    p.add_argument("--dev-host", action="append", default=[])
    p.add_argument("--access-emails-file")
    p.add_argument("--country-allow", default="", help="e.g. US,CA: challenge everyone else")
    p.add_argument("--ssl-strict", action="store_true")
    p.add_argument("--security-high", action="store_true")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    args.countries = [c.strip().upper() for c in args.country_allow.split(",") if c.strip()]
    args.emails = read_emails(args.access_emails_file)
    return args


def main(argv=None, transport=urllib_transport) -> int:
    args = parse(argv)
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not token:
        print("Set CLOUDFLARE_API_TOKEN (it is never printed).", file=sys.stderr)
        return 2
    cf = Client(token, transport)
    plan = build_plan(cf, args)
    hosts = (
        f"portal {args.portal_host}, {len(args.alias_host)} alias(es), "
        f"{len(args.dev_host)} dev host(s)"
    )
    print(f"Cloudflare edge for {args.zone}: {hosts}")
    for item in plan:
        print(item.show())
    changes = [i for i in plan if i.status == "change"]
    unreadable = [i for i in plan if i.status == "unreadable"]
    if unreadable:
        perms = sorted({i.permission for i in unreadable})
        print("Missing token permissions: " + "; ".join(perms))
    if args.check:
        return 1 if changes else (2 if unreadable else 0)
    if not args.apply:
        print(
            f"Dry run: {len(changes)} change(s) shown, nothing changed. Add --apply to make them."
        )
        return 0
    done = 0
    for item in changes:
        print(f"applying: {item.name}")
        try:
            item.apply()
        except ApiError as exc:
            print(f"stopped at {item.name}: {exc}. {done} item(s) applied before it.")
            return 1
        done += 1
    print(f"Applied {done} item(s). Run again without --apply to confirm nothing is left.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
