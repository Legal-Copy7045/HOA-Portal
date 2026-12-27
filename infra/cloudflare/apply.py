#!/usr/bin/env python3
"""The portal's Cloudflare edge, as a plan you read before anything changes
(D156, owner 2026-11-30).

    python3 infra/cloudflare/apply.py --zone oakcreekhoa.com \
        --portal-host portal.oakcreekhoa.com --dev-host portal-dev.oakcreekhoa.com
    ... --apply                         # make exactly the changes the plan shows;
                                        # exit 2 when an item could not be read
    ... --check                         # exit 1 when the live zone differs, 2 when unreadable
    ... --access-emails-file emails.txt # one address a line: who may open /ops/
    ... --alias-host www.example.org    # protected like the portal, redirected to it
    ... --old-host prod.example.org     # an old address: 301 to the portal host
    ... --challenge-host <dev host>     # another host in the zone: country challenge only
    ... --cutover --tunnel prod --check-url https://<host on prod>/healthz [--apply]
                                        # deployment day; rollback file first
    ... --rollback <file> --apply       # put back what a cutover changed
    ... --production                    # the production zone only (D-EDGE): Bot Fight
                                        # Mode and the sign-in rate limit on every code page
    ... --healthz-bypass <dev host>     # the test site: /healthz past Access (D-EDGE)
    ... --static-bypass <dev host>      # a dev host's /static/ past Access (Clarity replays)
    ... --account <account id>          # the domain is in two Cloudflare accounts: this one's
    ... --leave-dnssec                  # report DNSSEC, never turn it on (around a move)

Dry run by default: it only reads, then prints item by item what it would
change and what it could not read (with the token permission that item needs).
``--apply`` makes only the shown changes, one item at a time, and stops at the
first error. Going back to an older release's plan takes back the Claude connector's
firewall rule but not its configuration rule, which that plan doesn't know: remove it by
hand (Rules, Configuration Rules). The token comes from CLOUDFLARE_API_TOKEN and is never printed;
email addresses are never printed either, only how many. Standard library only.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import http.client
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
PERM_CONFIG = "Zone → Config Rules: Edit"
PERM_ACCESS = "Account → Access: Apps and Policies: Edit"
PERM_ZONE_READ = "Zone → Zone: Read"
PERM_TUNNEL = "Account → Cloudflare Tunnel: Edit"
PERM_DNS_EDIT = "Zone → DNS: Edit"
PERM_BOTS = "Zone → Bot Management: Edit"
PERM_PAGE_SHIELD = "Zone → Page Shield: Edit"
# Bot management settings sent back unchanged when the AI crawler block is set.
BOT_KEPT = (
    "fight_mode",
    "enable_js",
    "is_robots_txt_managed",
    "crawler_protection",
    "content_bots_protection",
    "ai_bots_migration_opt_out",
    "bot_preference_sync_enabled",
)
TUNNEL_SUFFIX = ".cfargotunnel.com"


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

    @property
    def record_conflict(self) -> bool:
        """A DNS record refused because the name already has one it can't sit beside."""
        return self.status < 500 and bool({81053, 81054, 81057, 81058} & set(self.codes))


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None):
    """(status, parsed JSON). The only function that touches the network."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc)
        except (OSError, ValueError, http.client.HTTPException):
            # The reply was cut off on its way: still a refusal like any other, so putting
            # the other records back goes on (#522).
            return exc.code, {"success": False, "errors": []}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # No answer (time-out, dropped connection) or not JSON: an ApiError like
        # any other, so every "put it back" step still runs. URLError is an OSError.
        reason = f"no usable answer from Cloudflare ({type(exc).__name__})"
        return 599, {"success": False, "errors": [{"message": reason}]}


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
        # Done only when Cloudflare says so: a reply of another shape is a refusal like any
        # other, so every "put it back" step still runs (#522).
        payload = payload if isinstance(payload, dict) else {}
        if status >= 400 or payload.get("success") is not True:
            errors = payload.get("errors")
            errors = errors if isinstance(errors, list) else []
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
    status: str = "ok"  # ok | change | unreadable | note | needs-input | refused
    lines: list[str] = field(default_factory=list)
    apply: object = None  # a callable that makes the change

    def show(self) -> str:
        mark = {
            "ok": "OK        ",
            "change": "CHANGE    ",
            "unreadable": "CAN'T READ",
            "note": "NOTE      ",
            "needs-input": "NEEDS     ",
            "refused": "REFUSED   ",
        }[self.status]
        head = f"[{mark}] {self.name}"
        if self.status == "unreadable":
            head += f"  (the token needs: {self.permission})"
        return "\n".join([head, *[f"             {line}" for line in self.lines]])


# --- The plan ---------------------------------------------------------------------------


def host_expr(hosts: list[str]) -> str:
    return "http.host in {" + " ".join(json.dumps(h) for h in hosts) + "}"


def one_host_expr(host: str) -> str:
    return f"http.host eq {json.dumps(host)}"


def load_policy(args) -> dict:
    policy = json.loads(POLICY.read_text())
    if args.ssl_full:
        policy["zone_settings"]["ssl"] = "full"
    if args.security_high:
        policy["zone_settings"]["security_level"] = "high"
    return policy


def desired_custom_rules(
    policy: dict,
    hosts: list[str],
    countries: list[str],
    old: list[str] | tuple = (),
    challenge: list[str] | tuple = (),
    production: bool = False,
) -> list[dict]:
    """Each rule names the hosts its ``hosts`` key asks for (policy.json
    ``_custom_rules_hosts``): ``site`` the portal, aliases and dev hosts;
    ``site+old`` adds the old addresses; ``all`` adds the challenge-only hosts too;
    ``portal`` the portal host alone. A rule marked ``production`` is made only by
    the production run."""
    sets = {
        "site": list(hosts),
        "site+old": [*hosts, *old],
        "all": [*hosts, *challenge, *old],
    }
    rules = []
    for rule in policy["custom_rules"]:
        if rule.get("optional") and not countries:
            continue
        if rule.get("production") and not production:
            continue
        named = rule.get("hosts", "site")
        expr = rule["expression"].replace(
            "{hosts}", one_host_expr(hosts[0]) if named == "portal" else host_expr(sets[named])
        )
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


def desired_rate_limit(policy: dict, hosts: list[str], production: bool = False) -> dict:
    """The one rate-limit rule (Free plan). For the production zone it also
    covers every page that takes a code or a password once signed in
    (``production.rate_limit_paths``, D-EDGE)."""
    rl = policy["rate_limit"]
    wanted = list(rl["paths"])
    if production:
        wanted += [p for p in policy["production"]["rate_limit_paths"] if p not in wanted]
    paths = " or ".join(f"starts_with(http.request.uri.path, {json.dumps(p)})" for p in wanted)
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


def desired_config_rule(policy: dict, portal: str) -> dict:
    """The one configuration rule: the Claude connector's addresses skip the
    browser integrity check (production run only)."""
    rule = policy["config_rule"]
    return {
        "description": rule["description"],
        "action": "set_config",
        "action_parameters": dict(rule["action_parameters"]),
        "expression": rule["expression"].replace("{hosts}", one_host_expr(portal)),
        "enabled": True,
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


def desired_old_host_rule(policy: dict, portal_host: str, old: list[str]) -> dict:
    """An old address of the portal (owner 2026-12-16: prod.oakcreekhoa.com after the
    move to the apex) answers with a 301 to the portal host, path and query kept."""
    match = f"http.host eq {json.dumps(old[0])}" if len(old) == 1 else host_expr(old)
    return {
        "description": policy["old_host_redirect"]["description"],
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
        "expression": match,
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


def ruleset_item(
    cf, zone_id, name, phase, permission, wanted: list[dict], *, leave: tuple = ()
) -> Item:
    """One phase's entry point: our rules (description "hoa-portal: ...") are made to
    match ``wanted``; anyone else's rules in the phase are kept as they are, and so are
    ours named in ``leave`` (made by another kind of run: said, never removed, #469)."""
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

    def mine(rule) -> bool:
        words = str(rule.get("description", ""))
        return words.startswith(PREFIX) and words not in leave

    ours = [r for r in rules if mine(r)]
    others = [r for r in rules if not mine(r)]
    left = [r for r in others if str(r.get("description", "")) in leave]
    others = [r for r in others if r not in left]
    if phase == "http_request_firewall_managed":
        # Ours by the ruleset it runs (or its name): another managed ruleset
        # someone deployed in this phase is kept.
        targets = {(r.get("action_parameters") or {}).get("id") for r in wanted}
        names = {r.get("description") for r in wanted}
        ours = [
            r
            for r in rules
            if r.get("action") == "execute"
            and (
                (r.get("action_parameters") or {}).get("id") in targets
                or r.get("description") in names
            )
        ]
        others = [r for r in rules if r not in ours]
        left = []
    for r in left:
        item.lines.append(f"left alone: {r['description']} (made by the production run)")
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
    if len(have) == len(want) and all(r in want for r in have):
        item.lines.append("order changed")
    if others:
        item.lines.append(f"kept unchanged: {len(others)} rule(s) not made by this tool")

    def apply():
        keep = [
            {k: v for k, v in r.items() if k not in ("id", "version", "last_updated", "ref")}
            for r in others + left
        ]
        # Others' rules first, ours next, and the production run's last, where that run
        # writes them: a later check finds nothing to change (stand-in SIR-4508).
        at = len(others)
        cf.call("PUT", path, {"rules": keep[:at] + copy.deepcopy(wanted) + keep[at:]})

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


def edge_hsts_item(cf, zone_id, wanted: dict) -> Item:
    """HSTS on Cloudflare's own answers too (owner 2026-12-16, 0.117): the Access
    sign-in redirect and the apex redirect come from the edge, never the portal,
    so only the edge can put HSTS on them. The portal still sends its own."""
    item = Item("HSTS at the edge (every proxied host, no subdomains)", PERM_SETTINGS)
    try:
        value = cf.get(f"/zones/{zone_id}/settings/security_header") or {}
    except ApiError as exc:
        # Only a missing permission is a CAN'T READ; any other failure stops the
        # run (as for the zone settings), so --check and --apply never pass while
        # the required HSTS is unknown (0.117 PR review).
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    current = dict(value.get("value") or {})
    sts = dict(current.get("strict_transport_security") or {})
    todo = {k: v for k, v in wanted.items() if sts.get(k) != v}
    if not todo:
        item.lines.append(", ".join(f"{k}={v}" for k, v in wanted.items()))
        return item
    item.status = "change"
    item.lines += [f"{k}: {sts.get(k)} -> {v}" for k, v in todo.items()]

    def apply():
        # Only the HSTS fields this plan names change; nosniff and the rest stay.
        current["strict_transport_security"] = {**sts, **wanted}
        cf.call("PATCH", f"/zones/{zone_id}/settings/security_header", {"value": current})

    item.apply = apply
    return item


def dnssec_item(cf, zone_id, leave: bool = False) -> Item:
    """DNSSEC on, unless ``leave`` (``--leave-dnssec``): around a move of the domain it
    must stay off, or people can't reach the portal until the registry forgets it."""
    item = Item("DNSSEC", PERM_DNSSEC)
    try:
        current = cf.get(f"/zones/{zone_id}/dnssec") or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    status = current.get("status")
    if leave and status in ("active", "pending"):
        item.status = "note"
        item.lines.append(
            f"{status}; left as it is (--leave-dnssec): before a move, turn it off and wait "
            "until the registry no longer lists its DS record"
        )
        return item
    if status in ("active", "pending"):
        item.lines.append(status)
        if current.get("ds"):
            item.lines.append(f"DS record for the registrar: {current['ds']}")
        return item
    if leave:
        item.status = "note"
        item.lines.append(f"{status}; left as it is (--leave-dnssec): turn it on after the move")
        return item
    item.status = "change"
    item.lines.append(f"{status} -> active")
    if status == "pending-disabled":
        item.lines.append(
            "it is being turned off now, and this cancels that (--leave-dnssec leaves it)"
        )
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


# Include rules that name one person; anything else (everyone, an email domain, a
# group, an IP range, a service token, ...) lets in more than the named emails.
PERSON_RULES = {"email"}
# Decisions that never let anyone in more widely than the allow policies do.
SAFE_DECISIONS = {"allow", "deny"}


def open_policies(pols) -> list[str]:
    """Lines naming each Access policy that lets in more than the named emails:
    a decision other than allow/deny (bypass, non_identity, ...) or an allow
    policy with an include rule other than one email. Names only, never an address."""
    lines = []
    for n, pol in enumerate(pols or [], start=1):
        if not isinstance(pol, dict):
            continue
        name = str(pol.get("name") or "")[:60]
        if not name or "@" in name:  # a name may carry an address: never print one
            name = f"#{n}"
        decision = str(pol.get("decision") or "").lower()
        if decision not in SAFE_DECISIONS:
            lines.append(
                f"policy '{name}' lets people in without the email list: {decision or '?'}"
            )
            continue
        if decision != "allow":
            continue
        kinds = sorted(
            {
                key
                for rule in (pol.get("include") or [])
                if isinstance(rule, dict)
                for key in rule
                if key not in PERSON_RULES
            }
        )
        if kinds:
            lines.append(f"policy '{name}' allows more than the named emails: {', '.join(kinds)}")
    return lines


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
        # The policies are always read (EXP-001, 0.56.0 review): one that lets anyone
        # but the named emails in is drift, whether or not the email list was given.
        try:
            pols = cf.get(f"/accounts/{account_id}/access/apps/{app['id']}/policies") or []
        except ApiError as exc:
            if exc.denied:
                item.status = "unreadable"
                return item
            raise
        opening = open_policies(pols)
        changes += opening
        if emails:
            have = sorted(
                str((rule.get("email") or {}).get("email", "")).lower()
                for p in pols
                if isinstance(p, dict) and str(p.get("decision") or "allow").lower() == "allow"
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
        if opening and not emails:
            item.lines.append(
                "(--apply cannot remove that policy without --access-emails-file: "
                "give the file to replace the policies, or remove it in the dashboard)"
            )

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


def bot_fight_item(cf, zone_id) -> Item:
    """Bot Fight Mode is left off in production (owner, 2026-12-07): Cloudflare
    now refuses it unless JavaScript detections are on, and those inject an
    inline Cloudflare script that the portal's Content Security Policy
    (script-src 'self'; 'none' on the vendor form) blocks on every page. The
    plan only reports the zone's setting as a NOTE and never changes it."""
    item = Item("Bot Fight Mode (production zone)", PERM_BOTS, status="note")
    path = f"/zones/{zone_id}/bot_management"
    try:
        current = cf.get(path) or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    state = "on" if current.get("fight_mode") is True else "off"
    item.lines.append(
        f"{state}; left as it is: turning it on needs Cloudflare's JavaScript detections, "
        "whose inline script the portal's Content Security Policy blocks (owner 2026-12-07)"
    )
    return item


def leaked_credentials_item(cf, zone_id) -> Item:
    """Cloudflare's leaked-password check (owner 2026-12-16): the zone setting that
    feeds ``cf.waf.credential_check.password_leaked`` in the custom rule."""
    item = Item("Leaked password detection", PERM_WAF)
    path = f"/zones/{zone_id}/leaked-credential-checks"
    try:
        current = cf.get(path) or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    if current.get("enabled") is True:
        item.lines.append("on")
        return item
    item.status = "change"
    item.lines.append("off -> on")

    def apply():
        cf.call("POST", path, {"enabled": True})

    item.apply = apply
    return item


def script_monitor_item(cf, zone_id) -> Item:
    """Continuous script monitoring (Page Shield, owner 2026-12-16): report-only,
    it lists the scripts the pages load and never blocks one."""
    item = Item("Continuous script monitoring", PERM_PAGE_SHIELD)
    path = f"/zones/{zone_id}/page_shield"
    try:
        current = cf.get(path) or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    if current.get("enabled") is True:
        item.lines.append("on")
        return item
    item.status = "change"
    item.lines.append("off -> on")

    def apply():
        cf.call("PUT", path, {"enabled": True})

    item.apply = apply
    return item


def ai_bots_item(cf, zone_id, wanted: str) -> Item:
    """Cloudflare's AI crawler block (production zone, owner 2026-12-16). Only
    ``ai_bots_protection`` changes; Bot Fight Mode and JavaScript detections are
    sent back exactly as they were read."""
    item = Item("AI crawlers (production zone)", PERM_BOTS)
    path = f"/zones/{zone_id}/bot_management"
    try:
        current = cf.get(path) or {}
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    have = current.get("ai_bots_protection")
    if have == wanted:
        item.lines.append(f"ai_bots_protection={wanted}")
        return item
    item.status = "change"
    item.lines.append(f"ai_bots_protection: {have} -> {wanted}")
    body = {"ai_bots_protection": wanted}
    # Every other setting the API takes back is sent as it was read, so the PUT
    # changes nothing else (0.119.0 review BUG-003).
    for key in BOT_KEPT:
        if key in current:
            body[key] = current[key]

    def apply():
        cf.call("PUT", path, body)

    item.apply = apply
    return item


def _bypass_item(cf, account_id, policy, *, host, path, label, policy_name, site_ok) -> Item:
    """A separate Access application for ``<host>/<path>`` with one bypass
    policy (include everyone), made only when ``site_ok(site_app)`` accepts the
    host's whole-site application; otherwise REFUSED and nothing changes. Every
    other path keeps the whole-site application."""
    a = policy["access"]
    domain = f"{host}/{path}"
    item = Item(f"Access: {domain} bypassed ({label})", PERM_ACCESS)
    try:
        apps = cf.get(f"/accounts/{account_id}/access/apps?per_page=500") or []
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    by_domain = {str(x.get("domain", "")).rstrip("/"): x for x in apps}
    refusal = site_ok(by_domain.get(host))
    if refusal:
        item.status = "refused"
        item.lines.append(refusal)
        return item
    body = {
        "name": f"HOA portal: {domain} ({label})",
        "domain": domain,
        "type": "self_hosted",
        "session_duration": a["dev_session"],
        "app_launcher_visible": False,
        "policies": [{"name": policy_name, "decision": "bypass", "include": [{"everyone": {}}]}],
    }
    app = by_domain.get(domain)
    if app is None:
        item.status = "change"
        item.lines.append("create: a bypass for this one path; the rest of the site keeps Access")

        def apply_create():
            cf.call("POST", f"/accounts/{account_id}/access/apps", body)

        item.apply = apply_create
        return item
    try:
        pols = cf.get(f"/accounts/{account_id}/access/apps/{app['id']}/policies") or []
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return item
        raise
    decisions = sorted(str(p.get("decision") or "").lower() for p in pols if isinstance(p, dict))
    # For everyone, with nobody left out: one narrowed by hand is not the bypass wanted.
    everyone = decisions == ["bypass"] and (
        pols[0].get("include") == [{"everyone": {}}]
        and not pols[0].get("exclude")
        and not pols[0].get("require")
    )
    if everyone:
        item.lines.append("in place")
        return item
    item.status = "change"
    item.lines.append(f"policies {decisions or 'none'} -> one bypass")

    def apply_update():
        cf.call("PUT", f"/accounts/{account_id}/access/apps/{app['id']}", body)

    item.apply = apply_update
    return item


def healthz_bypass_item(cf, account_id, host: str, policy: dict) -> Item:
    """The test site's /healthz past Cloudflare Access (D-EDGE): a separate
    Access application for ``<host>/healthz`` with one bypass policy, made
    only beside the test site's own whole-site application
    (``access.test_site_app_id``), so an uptime monitor can read it. /healthz
    answers a status word only; every other path stays behind Access."""
    known = policy["access"]["test_site_app_id"]

    def site_ok(site):
        if site is None or site.get("id") != known:
            return (
                "the host's whole-site Access application is not the test site's known one: "
                "no bypass made (it is for the test site only)"
            )
        return ""

    return _bypass_item(
        cf,
        account_id,
        policy,
        host=host,
        path="healthz",
        label="health check",
        policy_name="Health check",
        site_ok=site_ok,
    )


def static_bypass_item(cf, account_id, host: str, policy: dict) -> Item:
    """A dev or test host's /static/ past Cloudflare Access (0.79.0, owner
    2026-12-05), so Microsoft Clarity's servers can fetch the styling files
    (CSS, JavaScript, fonts, icons) to draw replays. Those files hold no data
    and are public on production anyway; every page, sign-in step and record
    stays behind Access. Made only beside the host's own whole-site Access
    application (refused when the host has none, so it never opens a path on
    a host that is not otherwise protected)."""

    def site_ok(site):
        if site is None or not site.get("id"):
            return (
                "the host has no whole-site Access application: no bypass made (the styling "
                "files are let past Access only on a host Access already protects)"
            )
        return ""

    return _bypass_item(
        cf,
        account_id,
        policy,
        host=host,
        path="static",
        label="styling files",
        policy_name="Styling files",
        site_ok=site_ok,
    )


def pick_zone(cf, args) -> tuple[dict | None, Item | None]:
    """(zone, None), or (None, the line that says why there is none). A domain that
    changed accounts is listed once in each: the one it left ("moved") is never picked,
    and with two left the run is refused until ``--account`` names one, so a plan is
    never made for, or applied to, the wrong account."""
    item = Item(f"Zone {args.zone}", PERM_ZONE_READ, status="refused")
    try:
        zones = cf.get(f"/zones?name={args.zone}") or []
    except ApiError as exc:
        if exc.denied:
            item.status = "unreadable"
            return None, item
        raise
    live = [z for z in zones if z.get("status") != "moved"]
    if args.account:
        zones = [z for z in zones if z["account"]["id"] == args.account]
    here = [z for z in live if z in zones]
    if len(here) == 1:
        return here[0], None
    if here:
        item.lines.append("in more than one Cloudflare account: name one with --account")
        item.lines += [f"account {z['account']['id']}: {z.get('status')}" for z in here]
    elif zones and live:
        item.lines.append("it left that account: leave out --account, or name the one it is in")
        item.lines += [f"account {z['account']['id']}: {z.get('status')}" for z in live]
    elif zones:
        item.lines.append("it moved to another Cloudflare account, which this token can't see")
    else:
        item.lines.append("not found in that account" if args.account else "not found")
    return None, item


def build_plan(cf: Client, args) -> list[Item]:
    policy = load_policy(args)
    zone, problem = pick_zone(cf, args)
    if zone is None:
        return [problem]
    zone_id, account_id = zone["id"], zone["account"]["id"]
    hosts = [args.portal_host, *args.alias_host, *args.dev_host]
    plan = [
        settings_item(cf, zone_id, policy["zone_settings"]),
        edge_hsts_item(cf, zone_id, policy["edge_hsts"]),
        dnssec_item(cf, zone_id, args.leave_dnssec),
        dns_item(cf, zone_id, [*hosts, *args.old_host], (args.portal_host, *args.alias_host)),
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
            desired_custom_rules(
                policy,
                hosts,
                args.countries,
                args.old_host,
                args.challenge_host,
                args.production,
            ),
            leave=()
            if args.production
            else tuple(r["description"] for r in policy["custom_rules"] if r.get("production")),
        ),
        leaked_credentials_item(cf, zone_id),
        *([script_monitor_item(cf, zone_id)] if policy.get("script_monitor") else []),
        ruleset_item(
            cf,
            zone_id,
            "Rate limit: sign-in steps",
            "http_ratelimit",
            PERM_WAF,
            [desired_rate_limit(policy, hosts, args.production)],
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
    if args.alias_host or args.old_host:
        # The old address first, then www (the order Cloudflare runs them in).
        redirects = []
        if args.old_host:
            redirects.append(desired_old_host_rule(policy, args.portal_host, args.old_host))
        if args.alias_host:
            redirects.append(desired_redirect_rule(args.portal_host, args.alias_host))
        plan.append(
            ruleset_item(
                cf,
                zone_id,
                "Redirect: "
                + ", ".join([*args.old_host, *args.alias_host])
                + f" to {args.portal_host}",
                "http_request_dynamic_redirect",
                PERM_REDIRECT,
                redirects,
            )
        )
    if args.production:
        plan.append(
            ruleset_item(
                cf,
                zone_id,
                "Configuration: the Claude connector skips the browser check",
                "http_config_settings",
                PERM_CONFIG,
                [desired_config_rule(policy, args.portal_host)],
            )
        )
        plan.append(bot_fight_item(cf, zone_id))
        plan.append(ai_bots_item(cf, zone_id, policy["production"]["ai_bots_protection"]))
    plan += access_items(cf, account_id, args, policy)
    for host in args.healthz_bypass:
        plan.append(healthz_bypass_item(cf, account_id, host, policy))
    for host in args.static_bypass:
        plan.append(static_bypass_item(cf, account_id, host, policy))
    return plan


# --- Cutover: the portal's hostnames move to the tunnel (owner 2026-12-01) -------------
#
# A separate mode, never part of the normal plan. The dry run shows the exact DNS and
# tunnel changes; --apply first writes a rollback file, then adds the public hostnames to
# the tunnel's ingress and replaces the hosts' A/AAAA records with proxied CNAMEs to the
# tunnel. Only A, AAAA and CNAME records on the portal and alias names are ever touched
# (never MX, TXT or DKIM). Record contents are never printed, only counts and types.

PORTAL_TYPES = ("A", "AAAA", "CNAME")


def default_fetch(url: str) -> int:
    """The HTTP status of a GET to ``url`` (https only, no redirects followed)."""
    if not url.startswith("https://"):
        return 0

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(url, timeout=20) as resp:  # nosec B310 - https only, checked above
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        return 0


def find_tunnel(cf, account_id: str, ref: str):
    rows = cf.get(f"/accounts/{account_id}/cfd_tunnel?is_deleted=false&per_page=100") or []
    for row in rows:
        if row.get("id") == ref or row.get("name") == ref:
            return row
    return None


def _record_view(r: dict) -> dict:
    return {k: r.get(k) for k in ("type", "name", "content", "proxied", "ttl") if k in r}


def _put_back(cf, base: str, host: str, records: list[dict]) -> None:
    """Never leave the name without a record. A lost answer to a DELETE says
    nothing: every old record is asked for again, and one that is still there
    conflicts."""
    for r in records:
        try:
            cf.call("POST", base, _record_view(r))
        except ApiError as exc:
            if exc.record_conflict:
                continue
            print(
                f"  {host}: the old {r['type']} record could NOT be put back ({exc}); run "
                "--rollback with the rollback file",
                file=sys.stderr,
            )


def _ingress_matches(rule: dict, host: str) -> bool:
    """Whether a tunnel ingress rule can take requests for ``host``."""
    name = rule.get("hostname") or "*"
    return name in ("*", host) or (name.startswith("*.") and host.endswith(name[1:]))


def cutover_plan(cf, args, policy, fetch=default_fetch):
    """(items, state): the cutover's items and what --apply needs (rollback data)."""
    hosts = [args.portal_host, *args.alias_host]
    zone, problem = pick_zone(cf, args)
    if zone is None:
        return [problem], {}
    zone_id, account_id = zone["id"], zone["account"]["id"]
    items: list[Item] = []
    state = {"zone": args.zone, "zone_id": zone_id, "account_id": account_id}

    gate = Item("Tunnel and portal ready", PERM_TUNNEL)
    items.append(gate)
    try:
        tunnel = find_tunnel(cf, account_id, args.tunnel)
    except ApiError as exc:
        if exc.denied:
            gate.status = "unreadable"
            return items, state
        raise
    if tunnel is None:
        gate.status = "refused"
        gate.lines.append(f"no tunnel named or numbered {args.tunnel!r}")
        return items, state
    tid = tunnel["id"]
    state["tunnel_id"] = tid
    conns = len(tunnel.get("connections") or [])
    if not conns:
        gate.status = "refused"
        gate.lines.append("the tunnel has no active connections: start the portal's cloudflared")
        return items, state
    gate.lines.append(f"tunnel {tunnel.get('name')}: {conns} connection(s)")
    if not args.check_url:
        gate.status = "refused"
        gate.lines.append(
            "give --check-url: the portal's /healthz on a hostname already on this tunnel"
        )
        return items, state
    code = fetch(args.check_url)
    if code != 200:
        gate.status = "refused"
        gate.lines.append(f"the check URL answered {code or 'nothing'}, not 200")
        return items, state
    gate.lines.append("the portal answers on the check URL (200)")

    # (a) The tunnel's ingress.
    service = policy.get("tunnel_service", "http://web:8000")
    ingress_item = Item("Tunnel public hostnames", PERM_TUNNEL)
    items.append(ingress_item)
    conf_path = f"/accounts/{account_id}/cfd_tunnel/{tid}/configurations"
    try:
        conf = (cf.get(conf_path) or {}).get("config") or {}
    except ApiError as exc:
        if exc.denied:
            ingress_item.status = "unreadable"
            return items, state
        raise
    ingress = list(conf.get("ingress") or [])
    state["ingress"] = copy.deepcopy(conf)
    named = [r for r in ingress if r.get("hostname")]
    # Rules for every name: the catch-all last, and any with only a path before it.
    catch_all = [r for r in ingress if not r.get("hostname") and not r.get("path")]
    catch_all = catch_all[-1:] or [{"service": "http_status:404"}]
    paths = [r for r in ingress if not r.get("hostname") and r.get("path")]
    # The first rule that matches a request is the one used: a portal host is
    # in place only when that rule is its own, for every path, to the portal.
    in_place = {}
    for host in hosts:
        first = next((r for r in ingress if _ingress_matches(r, host)), {})
        in_place[host] = (
            first.get("hostname") == host
            and not first.get("path")
            and first.get("service") == service
        )
    own = {}
    for r in named:
        if r["hostname"] in hosts and not r.get("path") and r.get("service") == service:
            own.setdefault(r["hostname"], r)  # with any settings it has
    # The portal's own hosts first, before a wildcard that would take them.
    new_named = [own.get(host, {"hostname": host, "service": service}) for host in hosts]
    # Every other rule stays, in its order.
    new_named += [
        r for r in ingress if r in paths or (r.get("hostname") and r["hostname"] not in hosts)
    ]
    for host in hosts:
        if in_place[host]:
            ingress_item.lines.append(f"{host} -> {service} (already)")
        else:
            ingress_item.status = "change"
            ingress_item.lines.append(f"add: {host} -> {service}")
    if ingress_item.status == "change":
        kept = [id(r) for r in new_named]
        for r in named:
            if id(r) not in kept and (r.get("path") or r.get("service") != service):
                where = r["hostname"] + (f" {r['path']}" if r.get("path") else "")
                ingress_item.lines.append(f"remove: {where} -> {r.get('service')}")
        for r in paths:
            ingress_item.lines.append(
                f"kept, but no longer for the names above: {r['path']} -> {r.get('service')}"
            )
        new_conf = {**conf, "ingress": new_named + catch_all}

        def apply_ingress():
            cf.call("PUT", conf_path, {"config": new_conf})

        ingress_item.apply = apply_ingress

    # (b) DNS: A/AAAA (or another CNAME) -> proxied CNAME to the tunnel.
    target = f"{tid}{TUNNEL_SUFFIX}"
    dns_item_ = Item("DNS: portal hostnames to the tunnel", PERM_DNS_EDIT)
    items.append(dns_item_)
    try:
        records = cf.get(f"/zones/{zone_id}/dns_records?per_page=500") or []
    except ApiError as exc:
        if exc.denied:
            dns_item_.status = "unreadable"
            return items, state
        raise
    old = [r for r in records if r.get("name") in hosts and r.get("type") in PORTAL_TYPES]
    state["records"] = [_record_view(r) for r in old]
    # BUG-006 (0.56.0 review): names with no record before get a new CNAME;
    # the rollback removes it again.
    state["created"] = sorted({h for h in hosts if not any(r["name"] == h for r in old)})
    steps = []
    for host in hosts:
        mine = [r for r in old if r["name"] == host]
        good = [
            r
            for r in mine
            if r["type"] == "CNAME" and r.get("content") == target and r.get("proxied")
        ]
        stale = [r for r in mine if r not in good]
        if good and not stale:
            dns_item_.lines.append(f"{host}: proxied CNAME to the tunnel (already)")
            continue
        dns_item_.status = "change"
        kinds = ", ".join(sorted({r["type"] for r in stale})) or "none"
        dns_item_.lines.append(
            f"{host}: replace {len(stale)} record(s) ({kinds}) with a proxied CNAME to the tunnel"
        )
        steps.append((host, stale, bool(good)))
    if steps:

        def apply_dns():
            base = f"/zones/{zone_id}/dns_records"
            for host, stale, has_good in steps:
                cname = {
                    "type": "CNAME",
                    "name": host,
                    "content": target,
                    "proxied": True,
                    "ttl": 1,
                    "comment": f"{PREFIX} cutover",
                }
                created = has_good
                if not created:
                    try:
                        cf.call("POST", base, cname)
                        created = True
                    except ApiError as exc:
                        if not exc.record_conflict:
                            raise  # nothing removed: the old records still answer
                        # Cloudflare refuses a CNAME beside an A/AAAA on the same name:
                        # remove them first, then create, in this one step.
                        print(f"  {host}: removing the old record(s) first, then the CNAME")
                try:
                    for r in stale:
                        cf.call("DELETE", f"{base}/{r['id']}")
                    if not created:
                        cf.call("POST", base, cname)
                except ApiError:
                    if not created:
                        _put_back(cf, base, host, stale)
                    raise

        dns_item_.apply = apply_dns
    return items, state


def write_rollback(path: str, state: dict) -> None:
    data = {k: state[k] for k in ("zone", "zone_id", "account_id", "tunnel_id") if k in state}
    data["records"] = state.get("records", [])
    data["created"] = state.get("created", [])
    data["ingress"] = state.get("ingress", {})
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=1)


def _rollback_ingress(saved: dict, now: dict, hosts) -> dict:
    """The tunnel's configuration with the portal hostnames' rules as saved and every
    other rule as it is today, in today's order: a route another service got since stays.
    The first rule that matches is used, so each portal rule goes back before the rules it
    was before, and before any wildcard that would take its hostname (#619)."""
    was, rules = saved.get("ingress") or [], now.get("ingress") or []
    if not rules:
        return saved

    def key(rule):
        return rule.get("hostname"), rule.get("path")

    def takes(rule, host) -> bool:
        """A rule for every hostname, or a wildcard this one falls under."""
        name = rule.get("hostname") or ""
        return not name or (name.startswith("*.") and host.endswith(name[1:]))

    others = [r for r in rules if r.get("hostname") not in hosts]
    catch_all = [r for r in others if not r.get("hostname") and not r.get("path")]
    ordered = [r for r in others if r not in catch_all]
    for i in range(len(was) - 1, -1, -1):  # from the last, so they keep their own order
        old = was[i]
        if old.get("hostname") not in hosts:
            continue
        earlier, later = {key(r) for r in was[:i]}, {key(r) for r in was[i + 1 :]}
        places = [
            at
            for at, r in enumerate(ordered)
            if key(r) in later
            or (
                r.get("hostname") not in hosts
                and key(r) not in earlier
                and takes(r, old["hostname"])
            )
        ]
        ordered.insert(min(places, default=len(ordered)), old)
    end = catch_all[-1:] or [{"service": "http_status:404"}]
    return {**now, "ingress": [*ordered, *end]}


def _earlier_rollbacks(path, zone: str, state: dict) -> list[Path]:
    """The rollback files beside ``path`` of earlier cutover runs of the same tunnel and
    names, oldest first: another portal's file is no way back for this one (#619)."""

    def names(data) -> set:
        return {r.get("name") for r in data.get("records") or []} | set(data.get("created") or [])

    out = []
    for found in sorted(Path(path).parent.glob(f"cloudflare-rollback-{zone}-*.json")):
        try:
            data = json.loads(found.read_text())
            same = data.get("tunnel_id") == state.get("tunnel_id") and names(data) & names(state)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        if same:
            out.append(found)
    return out


def rollback_plan(cf, args) -> list[Item]:
    data = json.loads(Path(args.rollback).read_text())
    if data.get("zone") != args.zone:
        named = data.get("zone") or "no zone"
        line = f"it was written for {named}, not {args.zone}: nothing is put back"
        return [Item(f"Rollback file {args.rollback}", "", status="refused", lines=[line])]
    zone, problem = pick_zone(cf, args)
    if zone is None:
        return [problem]
    zone_id, account_id, tid = data["zone_id"], data["account_id"], data.get("tunnel_id")
    if (zone_id, account_id) != (zone["id"], zone["account"]["id"]):
        # Its tunnel and records belong there: there is nothing to go back to here.
        line = f"written for another zone or account (account {account_id}): nothing is put back"
        return [Item(f"Rollback file {args.rollback}", "", status="refused", lines=[line])]
    created = data.get("created")  # None: an older rollback file (before 0.56.1)
    hosts = sorted({r["name"] for r in data.get("records", [])} | set(created or []))
    items: list[Item] = []
    gone = False
    if tid and data.get("ingress"):
        ing = Item("Tunnel public hostnames: put back", PERM_TUNNEL, status="change")
        ing.lines.append(
            f"the rules of {', '.join(hosts) or 'the portal'} as saved; every other route stays"
        )

        path = f"/accounts/{account_id}/cfd_tunnel/{tid}/configurations"
        try:
            cf.get(path)  # before DNS goes back: a tunnel that can't be read stops it all
        except ApiError as exc:
            if exc.missing:  # deleted since: DNS can still go back
                gone = True
            elif exc.denied:
                ing.status = "unreadable"
            else:
                raise

        def apply_ingress():
            now = (cf.get(path) or {}).get("config") or {}
            cf.call("PUT", path, {"config": _rollback_ingress(data["ingress"], now, hosts)})

        ing.apply = apply_ingress
        if not gone:
            items.append(ing)
    # DNS first: the tunnel keeps its portal hostnames until the names stop
    # pointing at it. A name whose write fails gets its records back.
    dns = Item("DNS: put back the records from before the cutover", PERM_DNS_EDIT)
    try:
        records = cf.get(f"/zones/{zone_id}/dns_records?per_page=500") or []
    except ApiError as exc:
        if exc.denied:
            dns.status = "unreadable"
            return [dns, *items]
        raise
    now = [r for r in records if r.get("name") in hosts and r.get("type") in PORTAL_TYPES]
    dns.status = "change"
    if gone:
        dns.lines.append("the tunnel no longer exists, so its hostnames are not put back")
    dns.lines.append(
        f"remove {len(now)} record(s), restore {len(data.get('records', []))} record(s) "
        f"on {len(hosts)} name(s)"
    )
    if created:
        dns.lines.append(f"remove the cutover's new record on: {', '.join(created)}")
    if created is None:
        # An older rollback file does not say which names had no record
        # before: the saved ones are restored; these are left for a person.
        target = f"{tid}{TUNNEL_SUFFIX}" if tid else None
        unknown = sorted(
            {
                r["name"]
                for r in records
                if r.get("name") not in hosts
                and r.get("type") == "CNAME"
                and target
                and r.get("content") == target
            }
        )
        dns.lines.append(
            "this rollback file does not list the names the cutover created; "
            + (
                f"can't tell about: {', '.join(unknown)} (they point at the tunnel; "
                "remove them by hand if the cutover added them)"
                if unknown
                else "no other name points at the tunnel"
            )
        )

    def apply_dns():
        base = f"/zones/{zone_id}/dns_records"
        saved = data.get("records", [])
        for name in sorted({r["name"] for r in [*now, *saved]}):
            stale = [r for r in now if r["name"] == name]
            back = [r for r in saved if r["name"] == name]
            try:
                for r in stale:
                    cf.call("DELETE", f"{base}/{r['id']}")
                for r in back:
                    cf.call("POST", base, r)
            except ApiError:
                # A saved record that did arrive conflicts with the CNAME put
                # back: either way the name answers, and --rollback can run again.
                _put_back(cf, base, name, stale)
                raise

    dns.apply = apply_dns
    return [dns, *items]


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
        "--account",
        help="the Cloudflare account's id, when the token sees the domain in two accounts",
    )
    p.add_argument(
        "--leave-dnssec",
        action="store_true",
        help="report DNSSEC but never turn it on: before and just after the domain moves "
        "to another account or registrar",
    )
    p.add_argument(
        "--alias-host",
        action="append",
        default=[],
        help="e.g. www.example.org: protected like the portal and redirected to it",
    )
    p.add_argument(
        "--old-host",
        action="append",
        default=[],
        help="an old address of the portal (e.g. prod.example.org): 301 to the portal host",
    )
    p.add_argument("--dev-host", action="append", default=[])
    p.add_argument(
        "--challenge-host",
        action="append",
        default=[],
        help="another host in the zone (e.g. the dev site in a production run) that gets "
        "the country challenge only",
    )
    p.add_argument("--access-emails-file")
    p.add_argument("--country-allow", default="", help="e.g. US,CA: challenge everyone else")
    p.add_argument(
        "--ssl-full",
        action="store_true",
        help="plain Full instead of Full (strict): only for a zone with a proxied origin "
        "that has no valid certificate",
    )
    p.add_argument("--security-high", action="store_true")
    p.add_argument(
        "--production",
        action="store_true",
        help="this is the production zone (the 1.0 host): Bot Fight Mode and the wider "
        "sign-in rate limit",
    )
    p.add_argument(
        "--healthz-bypass",
        action="append",
        default=[],
        help="a dev or test host whose /healthz gets past Access (the test site only)",
    )
    p.add_argument(
        "--static-bypass",
        action="append",
        default=[],
        help="a dev or test host whose /static/ (CSS, JavaScript, fonts; no data) gets past "
        "Access so Microsoft Clarity can draw replays",
    )
    p.add_argument("--cutover", action="store_true", help="move the portal hosts to the tunnel")
    p.add_argument("--tunnel", help="the production tunnel's name or id (cutover)")
    p.add_argument("--check-url", help="https://<host on that tunnel>/healthz (cutover)")
    p.add_argument("--rollback-file", help="where cutover --apply writes the old state")
    p.add_argument("--rollback", help="a rollback file: put that state back (with --apply)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    if args.cutover and not args.tunnel:
        p.error("--cutover needs --tunnel")
    if args.cutover and args.rollback:
        p.error("--cutover and --rollback are separate runs")
    if args.production and args.dev_host:
        p.error("--production is a run for the production zone alone: no --dev-host")
    if args.production and args.healthz_bypass:
        p.error("--healthz-bypass is for the test site, never the production zone")
    unknown = [h for h in args.healthz_bypass if h not in args.dev_host]
    if unknown:
        p.error("--healthz-bypass takes a host also given as --dev-host")
    if args.production and args.static_bypass:
        p.error("--static-bypass is for a dev or test host, never the production zone")
    if [h for h in args.static_bypass if h not in args.dev_host]:
        p.error("--static-bypass takes a host also given as --dev-host")
    if args.challenge_host and not args.country_allow.strip():
        p.error("--challenge-host needs --country-allow (it only joins the country challenge)")
    production_hosts = {args.portal_host, *args.alias_host}
    others = {*args.static_bypass, *args.healthz_bypass, *args.dev_host, *args.challenge_host}
    if production_hosts & (others | set(args.old_host)):
        # 0.79.0 review R-4: never the production host by another flag.
        p.error("the portal host and its aliases are never a dev host, a bypass or an old host")
    if set(args.old_host) & others:
        p.error("an old host only redirects: never a dev, challenge or bypass host")
    if args.leave_dnssec and (args.cutover or args.rollback):
        p.error("--leave-dnssec belongs to the plan run: a cutover or rollback never touches it")
    if args.old_host and (args.cutover or args.rollback):
        p.error("--old-host belongs to the plan run, not a cutover or rollback")
    args.countries = [c.strip().upper() for c in args.country_allow.split(",") if c.strip()]
    args.emails = read_emails(args.access_emails_file)
    return args


def main(argv=None, transport=urllib_transport, fetch=default_fetch) -> int:
    args = parse(argv)
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "")
    if not token:
        print("Set CLOUDFLARE_API_TOKEN (it is never printed).", file=sys.stderr)
        return 2
    cf = Client(token, transport)
    state: dict = {}
    if args.rollback:
        plan = rollback_plan(cf, args)
    elif args.cutover:
        plan, state = cutover_plan(cf, args, load_policy(args), fetch)
    else:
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
    refused = [i for i in plan if i.status == "refused"]
    # Said on every run, but no failure: the email files are given only when wanted.
    if waiting := [i.name for i in plan if i.status == "needs-input"]:
        print("Not made without more from you (see NEEDS above): " + "; ".join(waiting))
    if args.check:
        return 1 if changes or refused else (2 if unreadable else 0)
    if refused:
        print("Refused (see REFUSED above): nothing changed.")
        return 1
    if not args.apply:
        print(
            f"Dry run: {len(changes)} change(s) shown, nothing changed. Add --apply to make them."
        )
        return 0
    if args.cutover:
        if unreadable:
            print("Cutover needs every item readable first: nothing changed.")
            return 1
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        path = args.rollback_file or f"cloudflare-rollback-{args.zone}-{stamp}.json"
        # A run that changes nothing has nothing to put back, and a file of it would
        # look like the way back while it holds the state after the cutover.
        if changes:
            earlier = _earlier_rollbacks(path, args.zone, state)
            write_rollback(path, state)
            print(f"rollback file written: {path} (mode 600; --rollback {path} --apply restores)")
            if earlier:
                print(
                    f"An earlier cutover run left {earlier[0]}: that one, not the new file, "
                    "holds the state from before the first run."
                )
    if args.rollback and unreadable:
        print("The rollback needs every item readable first: nothing changed.")
        return 1
    done = 0
    for item in changes:
        print(f"applying: {item.name}")
        try:
            item.apply()
        except ApiError as exc:
            print(f"stopped at {item.name}: {exc}. {done} item(s) applied before it.")
            return 1
        done += 1
    if unreadable:
        # A control the token cannot read was neither checked nor applied: the run
        # is not complete until the token has every permission (0.119 PR review).
        print(
            f"Applied {done} item(s), but {len(unreadable)} item(s) could not be read "
            "(see Missing token permissions above): the zone is not fully in line yet."
        )
        return 2
    print(f"Applied {done} item(s). Run again without --apply to confirm nothing is left.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
