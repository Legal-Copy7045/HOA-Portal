#!/usr/bin/env python3
"""The nightly walkthrough's report for the owner (.github/workflows/nightly-walkthrough.yml,
owner 2026-12-08): one self-contained folder that opens by double-click, no server.

    python3 regression/nightly_report.py --dest DIR [--out regression/out] [--commit SHA]
        [--ref main] [--started EPOCH] [--png]

Reads the walkthrough stage's output (out/walkthrough.json, the inventory: role -> desktop|phone
-> menu and pages; out/walkthrough-checks.json, the WALK- results, else out/walkthrough-crawl.json)
and writes into DIR:

    report.html          header (date, commit, version, how long, counts), the failing checks and
                         the pages that errored, an index by role, then one entry per page: role
                         and persona, URL path, title, desktop and phone screenshots side by side
                         (click to enlarge) and the page's checks, failures first
    walkthrough.json     the same data, structured, for a future automated reviewer
    shots/<role>/<desktop|phone>/<slug>.jpg   the screenshots (JPEG; --png keeps PNG)

The multi-person flows and the dark-mode phone pass (D201, owner 2026-12-10) come from
out/walk-flows.json (regression/flows/run.js) and out/walk-dark.json (regression/flows/dark.js):
report.html shows each flow (passed or failed, how long, the step that failed, its 1x
screenshots under shots/flows/) and each page's color-contrast violations in dark mode at 390 px;
a failed flow makes the night red. Their checks ("flow: ...", "dark phone: ...") are listed there,
not under a role's pages.

Checks are tied to a page by their wording (walkthrough.js: "<role> <width>: <page> <check>",
"<role>: <page> <check>", "<role> <width>: Homeowner Mode <page> <check>"), so any new per-page
check (the layout checks included) appears under its page without a change here; any other
check is listed under its role, or under "Other checks". URLs are paths only: no host, and query
values or path parts that could be tokens are replaced. Fictional demo data only.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
SCHEMA = "nightly-walkthrough/1"
WIDTHS = ("desktop", "phone")
ROLE_NAMES = {
    "owner": "Owner",
    "authorized": "Household member (authorized contact)",
    "view_only": "View-only contact",
    "tenant": "Tenant",
    "former_owner": "Former owner",
    "board": "Board member (no office)",
    "officer": "Officer",
    "manager": "Manager",
    "arc_reviewer": "ARC reviewer",
    "auditor": "Auditor",
    "sysadmin": "Sysadmin",
}
HOMEOWNER = "-homeowner"
NOT_RUN = "not produced by this run"
# Query keys that may carry something secret, and values that look like tokens.
SECRET_KEY = re.compile(r"token|key|secret|sig|code|auth|session|pass|otp|next|state|nonce", re.I)
SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.,-]{0,24}$")
TOKEN_PART = re.compile(
    r"^(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_:-]{20,}$"  # long mixed letters and digits
    r"|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",  # a UUID
    re.I,
)
# The demo server's own address, as console errors quote it: never in the report.
LOCAL = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?", re.I)
CHECK = re.compile(r"^(?P<role>[a-z_]+)(?: (?P<width>desktop|phone))?: (?P<rest>.*)$", re.S)


def clean_url(url: str) -> str:
    """The path of `url` only: no scheme, host or fragment; token-like path parts become
    {token}; query values kept only when short and plain under a harmless key."""
    parts = urlsplit(url or "")
    segments = ["{token}" if TOKEN_PART.match(s) else s for s in parts.path.split("/")]
    path = "/".join(segments) or "/"
    if not path.startswith("/"):
        path = "/" + path
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not SECRET_KEY.search(k) and SAFE_VALUE.match(k) and SAFE_VALUE.match(v)
    ]
    return path + ("?" + urlencode(kept, safe="{},") if kept else "")


# A token-like run inside any text (a check's wording, a screenshot's file name).
TOKEN_RUN = re.compile(
    r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{20,}"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)


def scrub(text: str) -> str:
    """Wording without the demo server's address or anything that could be a token."""
    return TOKEN_RUN.sub("{token}", LOCAL.sub("", text or ""))


def role_label(role: str) -> str:
    if role.endswith(HOMEOWNER):
        base = role[: -len(HOMEOWNER)]
        return f"{ROLE_NAMES.get(base, base)} (Homeowner Mode)"
    return ROLE_NAMES.get(role, role.replace("_", " ").capitalize())


def _load(out: Path) -> tuple[dict, list[dict]]:
    inventory = json.loads((out / "walkthrough.json").read_text(encoding="utf-8"))
    checks: list[dict] = []
    stage = out / "walkthrough-checks.json"
    crawl = out / "walkthrough-crawl.json"
    if stage.exists():
        data = json.loads(stage.read_text(encoding="utf-8"))
        checks = data.get("results", []) if isinstance(data, dict) else data
    elif crawl.exists():
        checks = json.loads(crawl.read_text(encoding="utf-8"))
    return inventory, checks


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# Checks shown in their own sections (D201), not under a role's pages.
OWN_SECTION = ("flow: ", "flows: ", "flows ran", "dark phone: ")


def _flows(out: Path, dest: Path, png: bool, seen: dict) -> list[dict]:
    """The night's flows from out/walk-flows.json: each with its steps and failure shots."""
    flows = []
    for flow in _load_json(out / "walk-flows.json").get("flows", []):
        shots = [
            {"who": s.get("who", ""), "src": _shot(s.get("file", ""), out, dest, png, seen)}
            for s in flow.get("shots", [])
        ]
        flows.append(
            {
                "key": scrub(flow.get("key", "")),
                "title": scrub(flow.get("title", "")),
                "status": "pass" if flow.get("status") == "pass" else "fail",  # nosec B105
                "seconds": int(flow.get("seconds") or 0),
                "failed_step": int(flow.get("failed_step") or 0),
                "detail": scrub(flow.get("detail", "")),
                "people": {scrub(k): scrub(v) for k, v in (flow.get("people") or {}).items()},
                "steps": [
                    {
                        "n": int(st.get("n") or 0),
                        "who": scrub(st.get("who", "")),
                        "what": scrub(st.get("what", "")),
                        "status": st.get("status", ""),
                        "detail": scrub(st.get("detail", "")),
                        "seconds": st.get("seconds", 0),
                    }
                    for st in flow.get("steps", [])
                ],
                "shots": [s for s in shots if s["src"]],
            }
        )
    return flows


def _dark(out: Path) -> list[dict]:
    """Every page of the dark-mode phone pass (the crawl's, then the flows')."""
    pages = _load_json(out / "walk-dark.json").get("pages", [])
    pages += _load_json(out / "walk-flows.json").get("dark", [])
    return [
        {
            "who": scrub(p.get("who", "")),
            "page": clean_url(p.get("key") or p.get("path") or ""),
            "elements": int(p.get("nodes") or 0),
            "error": scrub(p.get("error", "")),
            "examples": [
                {
                    "text": scrub(n.get("text") or n.get("target") or "")[:80],
                    "ratio": n.get("ratio", 0),
                    "colors": scrub(f"{n.get('fg', '')} on {n.get('bg', '')}"),
                }
                for v in p.get("violations", [])
                for n in v.get("nodes", [])
            ][:6],
        }
        for p in pages
    ]


def _parse_check(item: dict, roles: set[str]) -> dict:
    """Where a check belongs: (role, width, homeowner?, page key or '', the check's own words)."""
    found = CHECK.match(item.get("check", ""))
    where = {"role": "", "width": "", "homeowner": False, "key": "", "text": item.get("check", "")}
    if not found or found["role"] not in roles:
        return where
    rest = found["rest"]
    where.update(role=found["role"], width=found["width"] or "", text=rest)
    if rest.startswith("Homeowner Mode /"):
        where["homeowner"] = True
        rest = rest[len("Homeowner Mode ") :]
    if rest.startswith("/"):
        key, _, words = rest.partition(" ")
        where.update(key=key, text=words or rest)
    return where


# Artifact size (0.89.0; the first green walk was 241 MB): JPEG at quality 70, nothing wider
# than 1280 px (phone shots are 390 px and stay as they are), and identical pictures stored once.
JPEG_QUALITY = 70
MAX_SHOT_WIDTH = 1280


def _shot(src: str, out: Path, dest: Path, png: bool, seen: dict | None = None) -> str:
    """Copy one screenshot into dest/shots (JPEG unless png); its path relative to dest, or ''."""
    if not src:
        return ""
    shots = (out / "walkthrough").resolve()
    path = Path(src)
    path = (path if path.is_absolute() else ROOT / path).resolve()
    if not path.is_file() or path.is_symlink() or not path.is_relative_to(shots):
        return ""
    rel = Path(*(TOKEN_RUN.sub("token", part) for part in path.relative_to(shots).parts))
    target = dest / "shots" / rel
    if not png and seen is not None:
        try:
            from PIL import Image

            with Image.open(path) as img:
                digest = hashlib.sha256(
                    f"{img.size}".encode() + img.convert("RGB").tobytes()
                ).hexdigest()
            if digest in seen:
                return seen[digest]
        except Exception:  # nosec B110 - stored as usual below
            digest = ""
    else:
        digest = ""
    n = 1
    while target.with_suffix(".jpg").exists() or target.with_suffix(".png").exists():
        n += 1
        target = target.with_name(f"{rel.stem}-{n}{rel.suffix}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not png:
        try:
            from PIL import Image

            with Image.open(path) as img:
                if max(img.size) <= 65000:  # the JPEG size limit
                    target = target.with_suffix(".jpg")
                    rgb = img.convert("RGB")
                    if rgb.width > MAX_SHOT_WIDTH:
                        height = max(1, round(rgb.height * MAX_SHOT_WIDTH / rgb.width))
                        rgb = rgb.resize((MAX_SHOT_WIDTH, height), Image.LANCZOS)
                    # Saved fresh: no metadata is carried over.
                    rgb.save(target, "JPEG", quality=JPEG_QUALITY, optimize=True)
                    done = target.relative_to(dest).as_posix()
                    if digest and seen is not None:
                        seen[digest] = done
                    return done
        except Exception:  # noqa: S110 - fall back to a plain copy  # nosec B110
            pass
    shutil.copyfile(path, target.with_suffix(".png"))
    return target.with_suffix(".png").relative_to(dest).as_posix()


def _order(checks: list[dict]) -> list[dict]:
    rank = {"fail": 0, "warn": 1, "skip": 2, "pass": 3}  # nosec B105 - status words, not a password
    return sorted(checks, key=lambda c: rank.get(c["status"], 1))


def build(out: Path, dest: Path, *, commit="", ref="", started=None, png=False) -> dict:
    """Write report.html, walkthrough.json and shots/ into dest; the data written."""
    inventory, raw_checks = _load(out)
    dest.mkdir(parents=True, exist_ok=True)
    seen: dict[str, str] = {}  # picture digest -> stored path, so identical shots are kept once
    inv_roles = inventory.get("roles", {})
    roles = set(inv_roles)
    views: dict[str, dict] = {}  # role or role-homeowner -> {persona, pages: {key: page}}
    for role, by_width in inv_roles.items():
        persona = ""
        for width in WIDTHS:
            persona = persona or (by_width.get(width, {}).get("menu", {}) or {}).get("name", "")
        for view in (role, role + HOMEOWNER):
            pages: dict[str, dict] = {}
            menus = {}
            for width in WIDTHS:
                section = by_width.get(width) or {}
                if view != role:  # the Homeowner Mode pass of a role with the switch (D116)
                    section = section.get("homeowner_mode") or {}
                if not section:
                    continue
                menu_shot = out / "walkthrough" / view / width / "menu.png"
                menus[width] = (
                    _shot(str(menu_shot), out, dest, png, seen) if menu_shot.exists() else ""
                )
                for rec in section.get("pages", []):
                    key = rec.get("key") or rec.get("path") or "/"
                    page = pages.setdefault(
                        key,
                        {
                            "key": key,
                            "url": clean_url(rec.get("final") or rec.get("path") or key),
                            "requested": clean_url(rec.get("path") or key),
                            "title": rec.get("h1") or "",
                            "browser_title": rec.get("title") or "",
                            "reached_from": " / ".join(
                                x for x in (rec.get("via"), rec.get("from")) if x
                            ),
                            "status": {},
                            "screenshots": {},
                            "checks": [],
                        },
                    )
                    page["title"] = page["title"] or rec.get("h1") or ""
                    page["status"][width] = rec.get("status", 0)
                    page["screenshots"][width] = _shot(
                        rec.get("screenshot", ""), out, dest, png, seen
                    )
            if pages or view == role:
                views[view] = {
                    "role": view,
                    "label": role_label(view),
                    "persona": persona,
                    "menus": menus,
                    "pages": pages,
                    "checks": [],
                }
    other: list[dict] = []
    for item in raw_checks:
        # run.py lists every known WALK- ID; those this run did not produce are not results.
        if item.get("status") == "skip" and str(item.get("detail", "")).startswith(NOT_RUN):
            continue
        if str(item.get("check", "")).startswith(OWN_SECTION):
            continue  # the flows and dark-mode sections show these
        where = _parse_check(item, roles)
        check = {
            "id": item.get("id", ""),
            "check": scrub(item.get("check", "")),
            "words": scrub(where["text"]),
            "width": where["width"] or "both",
            "status": item.get("status", ""),
            "detail": scrub(item.get("detail", "")),
        }
        view = views.get(where["role"] + (HOMEOWNER if where["homeowner"] else ""))
        if view is None:
            other.append(check)
        elif where["key"] and where["key"] in view["pages"]:
            view["pages"][where["key"]]["checks"].append(check)
        else:
            view["checks"].append(check)

    data_roles = []
    failing, errored = [], []
    for view in views.values():
        pages = []
        for page in view["pages"].values():
            page["checks"] = _order(page["checks"])
            page["key"] = scrub(page["key"])
            page["anchor"] = _anchor(view["role"], page["key"])
            failed = [c for c in page["checks"] if c["status"] == "fail"]
            bad = [w for w, s in page["status"].items() if s != 200]
            opens = [c for c in failed if "opens a page" in c["words"]]
            page["errored"] = bool(bad or opens)
            if page["errored"]:
                why = ", ".join(f"{w}: HTTP {page['status'][w]}" for w in bad) or opens[0]["detail"]
                errored.append(
                    {
                        "role": view["role"],
                        "persona": view["persona"],
                        "url": page["url"],
                        "title": page["title"],
                        "why": why,
                        "anchor": page["anchor"],
                    }
                )
            for c in failed:
                failing.append(
                    {
                        "role": view["role"],
                        "persona": view["persona"],
                        "url": page["url"],
                        "width": c["width"],
                        "check": c["words"],
                        "detail": c["detail"],
                        "id": c["id"],
                        "anchor": page["anchor"],
                    }
                )
            pages.append(page)
        view["checks"] = _order(view["checks"])
        for c in view["checks"]:
            if c["status"] == "fail":
                failing.append(
                    {
                        "role": view["role"],
                        "persona": view["persona"],
                        "url": "",
                        "width": c["width"],
                        "check": c["words"],
                        "detail": c["detail"],
                        "id": c["id"],
                        "anchor": _anchor(view["role"], ""),
                    }
                )
        data_roles.append(
            {
                "role": view["role"],
                "label": view["label"],
                "persona": view["persona"],
                "menus": view["menus"],
                "checks": view["checks"],
                "pages": pages,
            }
        )
    other = _order(other)
    failing += [
        {
            "role": "",
            "persona": "",
            "url": "",
            "width": c["width"],
            "check": c["check"],
            "detail": c["detail"],
            "id": c["id"],
            "anchor": "other",
        }
        for c in other
        if c["status"] == "fail"
    ]
    all_checks = [c for r in data_roles for p in r["pages"] for c in p["checks"]]
    all_checks += [c for r in data_roles for c in r["checks"]] + other
    flows = _flows(out, dest, png, seen)
    dark = _dark(out)
    flow_checks = [
        {"status": c.get("status", "")}
        for c in raw_checks
        if str(c.get("check", "")).startswith(("flows: ", "flows ran"))
        and c.get("status") == "fail"
    ]
    failing += [
        {
            "role": "",
            "persona": "",
            "url": "",
            "width": "both",
            "check": f"flow: {f['title']}",
            "detail": f["detail"],
            "id": "",
            "anchor": f"flow-{f['key']}",
        }
        for f in flows
        if f["status"] == "fail"
    ]
    finished = time.time()
    version_file = ROOT / "VERSION"
    data = {
        "schema": SCHEMA,
        "generated": datetime.fromtimestamp(finished, UTC).isoformat(timespec="seconds"),
        "commit": commit,
        "ref": ref,
        "version": version_file.read_text().strip() if version_file.exists() else "",
        "seconds": round(finished - started) if started else inventory.get("seconds", 0),
        "crawl_seconds": inventory.get("seconds", 0),
        "widths": inventory.get("widths", {}),
        "counts": {
            "roles": len(inv_roles),
            "pages": sum(len(r["pages"]) for r in data_roles),
            "screenshots": sum(
                1 for r in data_roles for p in r["pages"] for s in p["screenshots"].values() if s
            ),
            "checks": len(all_checks),
            "passed": sum(c["status"] == "pass" for c in all_checks),
            "failed": sum(c["status"] == "fail" for c in all_checks),
            "pages_errored": len(errored),
            "flows": len(flows),
            "flows_failed": sum(f["status"] == "fail" for f in flows) + len(flow_checks),
            "dark_pages": len(dark),
            "dark_pages_with_violations": sum(1 for p in dark if p["elements"]),
        },
        "summary": {"failing_checks": failing, "errored_pages": errored},
        "roles": data_roles,
        "other_checks": other,
        "flows": flows,
        "dark_mode": dark,
    }
    (dest / "walkthrough.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    (dest / "report.html").write_text(render(data), encoding="utf-8")
    return data


def _anchor(role: str, key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", f"{role} {key}".lower()).strip("-") or "page"


def _duration(seconds: int) -> str:
    h, rem = divmod(int(seconds or 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h} h {m} min" if h else f"{m} min {s} s"


CSS = """
:root{--fg:#1d2433;--muted:#5b6475;--line:#d9dee7;--bg:#fff;--soft:#f4f6f9;--bad:#b3261e;
--badbg:#fdecea;--ok:#1e7b34;--okbg:#e8f5ec;--warn:#8a5a00;--warnbg:#fff4dc;--link:#1b5fbf}
@media (prefers-color-scheme:dark){:root{--fg:#e6e9ef;--muted:#a3abba;--line:#343b48;--bg:#14181f;
--soft:#1c212b;--bad:#ff8a80;--badbg:#3a1d1b;--ok:#81c995;--okbg:#17301f;--warn:#f6c26b;
--warnbg:#36290f;--link:#8ab4f8}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;
color:var(--fg);background:var(--bg)}main{max-width:1280px;margin:0 auto;padding:16px}
a{color:var(--link)}h1{font-size:1.6rem;margin:.2em 0}h2{font-size:1.3rem;margin:1.6em 0 .4em;
padding-top:.6em;border-top:2px solid var(--line)}h3{font-size:1.05rem;margin:0}
code{font:13px ui-monospace,Menlo,Consolas,monospace;word-break:break-all}
td code{word-break:normal;overflow-wrap:anywhere}
.meta{display:flex;flex-wrap:wrap;gap:8px 20px;color:var(--muted);margin:.4em 0 1em}
.meta b{color:var(--fg)}.counts{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 1em}
.count{background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:8px 12px;min-width:110px}
.count b{display:block;font-size:1.3rem}.count.bad b{color:var(--bad)}
table{border-collapse:collapse;width:100%;margin:.4em 0 1em}th,td{text-align:left;padding:5px 8px;
border-bottom:1px solid var(--line);vertical-align:top}th{background:var(--soft);font-weight:600}
.fail{color:var(--bad);font-weight:600}.pass{color:var(--ok)}.warn,.skip{color:var(--warn)}
.page{border:1px solid var(--line);border-radius:10px;padding:12px;margin:12px 0;background:var(--bg)}
.page.has-fail{border-color:var(--bad)}.page-head{display:flex;flex-wrap:wrap;gap:4px 14px;
align-items:baseline}.who{color:var(--muted);font-size:.9rem}
.shots{display:grid;grid-template-columns:3fr 1fr;gap:12px;margin:10px 0}
.shots figure{margin:0}.shots figcaption{font-size:.85rem;color:var(--muted)}
.shots a{display:block;max-height:420px;overflow:hidden;border:1px solid var(--line);border-radius:6px;
background:var(--soft)}.shots img{display:block;width:100%;height:auto}
.checks{list-style:none;padding:0;margin:6px 0 0}.checks li{padding:2px 0}
.checks .detail{color:var(--muted);font-size:.9rem}details summary{cursor:pointer;color:var(--muted)}
.badge{display:inline-block;padding:0 7px;border-radius:9px;font-size:.8rem;font-weight:600}
.badge.fail{background:var(--badbg)}.badge.pass{background:var(--okbg)}
.menus{display:flex;flex-wrap:wrap;gap:12px}.menus figure{margin:0;max-width:300px}
.menus a{display:block;max-height:260px;overflow:hidden;border:1px solid var(--line);border-radius:6px}
.menus img{width:100%}.top{font-size:.85rem}
@media (max-width:700px){.shots{grid-template-columns:1fr}}
"""


def _e(text) -> str:
    return html.escape(str(text or ""))


def _status(status: str) -> str:
    words = {"fail": "Fails", "pass": "Passes", "skip": "Skipped", "warn": "Warning"}  # nosec B105 - status words, not a password
    return f'<span class="badge {_e(status)}">{words.get(status, _e(status))}</span>'


def _check_list(checks: list[dict]) -> str:
    if not checks:
        return '<p class="who">No automated checks for this page.</p>'
    failed = [c for c in checks if c["status"] != "pass"]
    passed = [c for c in checks if c["status"] == "pass"]
    rows = "".join(
        f'<li>{_status(c["status"])} {_e(c["words"])} <span class="who">({_e(c["width"])})</span>'
        + (f'<div class="detail">{_e(c["detail"])}</div>' if c["detail"] else "")
        + "</li>"
        for c in failed
    )
    ok = ""
    if passed:
        ok = (
            f"<details><summary>{len(passed)} check(s) pass</summary><ul class=checks>"
            + "".join(
                f'<li>{_status("pass")} {_e(c["words"])} <span class="who">({_e(c["width"])})</span></li>'
                for c in passed
            )
            + "</ul></details>"
        )
    return f"<ul class=checks>{rows}</ul>{ok}"


def _figure(label: str, src: str) -> str:
    if not src:
        return f"<figure><figcaption>{label}: no screenshot</figcaption></figure>"
    return (
        f'<figure><a href="{_e(src)}" target="_blank" title="Open full size">'
        f'<img src="{_e(src)}" alt="{label} screenshot" loading="lazy"></a>'
        f"<figcaption>{label} (click to enlarge)</figcaption></figure>"
    )


def render(data: dict) -> str:
    counts = data["counts"]
    when = datetime.fromisoformat(data["generated"])
    eastern = when.astimezone(ZoneInfo("America/New_York"))
    head = (
        f"<h1>Nightly walkthrough, {eastern:%B} {eastern.day}, {eastern:%Y}</h1>"
        '<div class="meta">'
        f"<span>Finished <b>{eastern:%-I:%M %p} ET</b> ({when:%H:%M} UTC)</span>"
        f"<span>Commit <b><code>{_e(data['commit'][:10])}</code></b>"
        + (f" on <b>{_e(data['ref'])}</b>" if data["ref"] else "")
        + "</span>"
        f"<span>Version <b>{_e(data['version'])}</b></span>"
        f"<span>Took <b>{_duration(data['seconds'])}</b> (the walk itself {_duration(data['crawl_seconds'])})</span>"
        "</div>"
    )
    boxes = [
        ("Roles", counts["roles"], False),
        ("Pages", counts["pages"], False),
        ("Screenshots", counts["screenshots"], False),
        ("Checks passed", counts["passed"], False),
        ("Checks failed", counts["failed"], counts["failed"] > 0),
        ("Pages errored", counts["pages_errored"], counts["pages_errored"] > 0),
        ("Flows failed", counts.get("flows_failed", 0), counts.get("flows_failed", 0) > 0),
        ("Dark-mode pages with low contrast", counts.get("dark_pages_with_violations", 0), False),
    ]
    head += (
        '<div class="counts">'
        + "".join(
            f'<div class="count{" bad" if bad else ""}"><b>{n}</b>{label}</div>'
            for label, n, bad in boxes
        )
        + "</div>"
    )

    failing = data["summary"]["failing_checks"]
    errored = data["summary"]["errored_pages"]
    summary = "<h2 id=summary>Summary</h2>"
    if errored:
        summary += f"<h3>Pages that errored ({len(errored)})</h3><table><tr><th>Role</th><th>Page</th><th>What happened</th></tr>"
        summary += (
            "".join(
                f'<tr><td>{_e(role_label(p["role"]))}</td><td><a href="#{_e(p["anchor"])}"><code>{_e(p["url"])}</code></a>'
                f" {_e(p['title'])}</td><td>{_e(p['why'])}</td></tr>"
                for p in errored
            )
            + "</table>"
        )
    else:
        summary += "<p>No page errored.</p>"
    if failing:
        summary += f"<h3>Failing checks ({len(failing)})</h3><table><tr><th>Role</th><th>Page</th><th>Screen</th><th>Check</th><th>Detail</th></tr>"
        summary += (
            "".join(
                f"<tr><td>{_e(role_label(f['role']) if f['role'] else '')}</td>"
                f'<td><a href="#{_e(f["anchor"])}">{("<code>" + _e(f["url"]) + "</code>") if f["url"] else "(whole role)"}</a></td>'
                f"<td>{_e(f['width'])}</td><td>{_e(f['check'])}</td><td>{_e(f['detail'][:300])}</td></tr>"
                for f in failing
            )
            + "</table>"
        )
    else:
        summary += "<p>Every automated check passed.</p>"

    summary += _render_flows(data.get("flows", [])) + _render_dark(data.get("dark_mode", []))
    index = "<h2 id=roles>Index by role</h2><table><tr><th>Role</th><th>Persona</th><th>Pages</th><th>Failing checks</th></tr>"
    for role in data["roles"]:
        fails = sum(c["status"] == "fail" for p in role["pages"] for c in p["checks"])
        fails += sum(c["status"] == "fail" for c in role["checks"])
        index += (
            f'<tr><td><a href="#{_e(_anchor(role["role"], ""))}">{_e(role["label"])}</a></td>'
            f"<td>{_e(role['persona'])}</td><td>{len(role['pages'])}</td>"
            f'<td class="{"fail" if fails else "pass"}">{fails}</td></tr>'
        )
    index += "</table>"

    body = []
    for role in data["roles"]:
        part = [
            f'<h2 id="{_e(_anchor(role["role"], ""))}">{_e(role["label"])}'
            + (
                f' <span class="who">signed in as {_e(role["persona"])}</span>'
                if role["persona"]
                else ""
            )
            + '</h2><p class="top"><a href="#roles">Back to the index</a></p>'
        ]
        if any(role["menus"].values()):
            part.append(
                '<div class="menus">'
                + "".join(
                    _figure(f"{w.capitalize()} menu", s) for w, s in role["menus"].items() if s
                )
                + "</div>"
            )
        if role["checks"]:
            part.append("<h3>Checks for the whole role</h3>" + _check_list(role["checks"]))
        for page in role["pages"]:
            has_fail = any(c["status"] == "fail" for c in page["checks"]) or page["errored"]
            status = " · ".join(f"{w} HTTP {s}" for w, s in page["status"].items() if s != 200)
            part.append(
                f'<section class="page{" has-fail" if has_fail else ""}" id="{_e(page["anchor"])}">'
                '<div class="page-head">'
                f"<h3><code>{_e(page['url'])}</code></h3>"
                f"<span>{_e(page['title'] or page['browser_title'] or '(no heading)')}</span>"
                f'<span class="who">{_e(role["label"])}'
                + (f" · {_e(role['persona'])}" if role["persona"] else "")
                + "</span>"
                + (f'<span class="fail">{_e(status)}</span>' if status else "")
                + "</div>"
                + (
                    f'<div class="who">Opened <code>{_e(page["requested"])}</code></div>'
                    if page["requested"] != page["url"]
                    else ""
                )
                + '<div class="shots">'
                + _figure("Desktop", page["screenshots"].get("desktop", ""))
                + _figure("Phone", page["screenshots"].get("phone", ""))
                + "</div>"
                + _check_list(page["checks"])
                + "</section>"
            )
        body.append("".join(part))
    if data["other_checks"]:
        body.append(
            '<h2 id="other">Other checks</h2>'
            + _check_list([{**c, "words": c["check"]} for c in data["other_checks"]])
        )
    title = f"Nightly walkthrough {data['generated'][:10]} {data['commit'][:7]}"
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>{_e(title)}</title><style>{CSS}</style></head><body><main>"
        + head
        + summary
        + index
        + "".join(body)
        + "</main></body></html>"
    )


def _render_flows(flows: list[dict]) -> str:
    """The flows (D201): a table, then each flow's steps; a failed flow opens with its shots."""
    if not flows:
        return "<h2 id=flows>Flows</h2><p>No flow ran.</p>"
    rows = "".join(
        f'<tr><td><a href="#flow-{_e(f["key"])}">{_e(f["title"])}</a></td><td>{_status(f["status"])}</td>'
        f"<td>{_duration(f['seconds'])}</td><td>{len(f['steps'])}</td>"
        f"<td>{_e(f['detail']) if f['status'] == 'fail' else ''}</td></tr>"
        for f in flows
    )
    failed = sum(f["status"] == "fail" for f in flows)
    out = [
        f"<h2 id=flows>Flows ({len(flows) - failed} of {len(flows)} passed)</h2>"
        "<p>Each multi-person process end to end in a real browser, each person signed in as "
        "themselves. A failed flow makes the night red.</p>"
        "<table><tr><th>Flow</th><th>Result</th><th>Took</th><th>Steps</th><th>Failed at</th></tr>"
        + rows
        + "</table>"
    ]
    for f in flows:
        people = ", ".join(f"{k}: {v}" for k, v in f["people"].items())
        steps = "".join(
            f"<li>{_status(st['status'])} {st['n']}. <b>{_e(st['who'])}</b> {_e(st['what'])} "
            f'<span class="who">({st["seconds"]} s)</span>'
            + (f'<div class="detail">{_e(st["detail"])}</div>' if st["detail"] else "")
            + "</li>"
            for st in f["steps"]
        )
        shots = "".join(_figure(_e(s["who"]), s["src"]) for s in f["shots"])
        out.append(
            f'<section class="page{" has-fail" if f["status"] == "fail" else ""}" id="flow-{_e(f["key"])}">'
            f'<div class="page-head"><h3>{_e(f["title"])}</h3>{_status(f["status"])}'
            f'<span class="who">{_duration(f["seconds"])}</span></div>'
            + (f'<div class="who">People: {_e(people)}</div>' if people else "")
            + (f'<p class="fail">{_e(f["detail"])}</p>' if f["status"] == "fail" else "")
            + (f'<div class="menus">{shots}</div>' if shots else "")
            + f"<details{' open' if f['status'] == 'fail' else ''}><summary>{len(f['steps'])} step(s)</summary>"
            f"<ul class=checks>{steps}</ul></details></section>"
        )
    return "".join(out)


def _render_dark(pages: list[dict]) -> str:
    """The dark-mode phone pass (D201): every page with text below WCAG AA contrast."""
    if not pages:
        return "<h2 id=dark>Dark mode on a phone</h2><p>The pass did not run.</p>"
    bad = [p for p in pages if p["elements"] or p["error"]]
    head = (
        f"<h2 id=dark>Dark mode on a phone ({len(pages) - len(bad)} of {len(pages)} pages clear)</h2>"
        "<p>Every page the walk opened, in dark mode at 390 px wide, checked with axe-core's "
        "color-contrast rule (WCAG 2 AA). Low contrast is a warning; it does not make the night red.</p>"
    )
    if not bad:
        return head + "<p>No page has text below the contrast it needs.</p>"
    rows = "".join(
        f"<tr><td>{_e(p['who'])}</td><td><code>{_e(p['page'])}</code></td>"
        f"<td>{_e(p['error']) or p['elements']}</td><td>"
        + "; ".join(f'"{_e(x["text"])}" {x["ratio"]}:1 ({_e(x["colors"])})' for x in p["examples"])
        + "</td></tr>"
        for p in sorted(bad, key=lambda p: (-p["elements"], p["who"], p["page"]))
    )
    return (
        head
        + "<table><tr><th>Who</th><th>Page</th><th>Elements</th><th>Examples (ratio, text on background)</th></tr>"
        + rows
        + "</table>"
    )


# How long a night's report is kept: red ones longer, so a failure can still be opened on the
# next nights, which show the same red for the same commit (0.89.0 security review, E-1).
# About 500 MB a night, and a private repository's artifacts share 1 GB (D-CI-BRUCE; 2 and 7 before).
RETENTION_DAYS = {"green": 1, "red": 1}


def classify(report_dir: Path) -> str:
    """The run's colour (0.89.0): "green" when the report's data shows no failed check, else "red".

    The step outcome alone cannot tell a crashed walk from failing checks, so this reads the
    data the report was built from. No data (the walk crashed, no report) is red too."""
    try:
        counts = json.loads((report_dir / "walkthrough.json").read_text(encoding="utf-8"))["counts"]
        failed, errored = int(counts["failed"]), int(counts["pages_errored"])
        flows = int(counts.get("flows_failed", 0))
    except (OSError, ValueError, KeyError, TypeError):
        print("No report data: the walk did not finish (see its log). The next night walks again.")
        return "red"
    if failed or errored or flows:
        print(
            f"{failed} check(s) failed, {errored} page(s) errored and {flows} flow(s) failed: "
            "open report.html in the artifact. The report is attached."
        )
        return "red"
    print("All checks passed.")
    return "green"


def verdict(report_dir: Path) -> int:
    """Exit code of the run's last step: 0 when green, 1 when red."""
    return 0 if classify(report_dir) == "green" else 1


def write_verdict_outputs(report_dir: Path) -> int:
    """Write verdict=red|green and retention=<days> to $GITHUB_OUTPUT; always exit 0."""
    colour = classify(report_dir)
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"verdict={colour}\nretention={RETENTION_DAYS[colour]}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dest", type=Path)
    parser.add_argument(
        "--classify",
        type=Path,
        metavar="REPORT_DIR",
        help="write verdict=red|green and retention=<days> to $GITHUB_OUTPUT (always exits 0)",
    )
    parser.add_argument(
        "--verdict",
        type=Path,
        metavar="REPORT_DIR",
        help="read a built report's walkthrough.json and exit 1 when any check failed (or it is missing)",
    )
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--commit", default="")
    parser.add_argument("--ref", default="")
    parser.add_argument(
        "--started", type=float, default=None, help="when the run began (epoch seconds)"
    )
    parser.add_argument("--png", action="store_true", help="keep the screenshots as PNG")
    parser.add_argument("--summary", type=Path, help="also write a short Markdown summary here")
    args = parser.parse_args(argv)
    if args.classify:
        return write_verdict_outputs(args.classify)
    if args.verdict:
        return verdict(args.verdict)
    if not args.dest:
        parser.error("--dest is required")
    if not (args.out / "walkthrough.json").exists():
        print(f"No walkthrough inventory in {args.out}: the walkthrough did not run (see its log).")
        return 1
    data = build(
        args.out, args.dest, commit=args.commit, ref=args.ref, started=args.started, png=args.png
    )
    c = data["counts"]
    lines = [
        f"## Nightly walkthrough {data['commit'][:7]}",
        f"{c['roles']} roles, {c['pages']} pages, {c['screenshots']} screenshots; "
        f"{c['passed']} checks passed, {c['failed']} failed; {c['pages_errored']} pages errored; "
        f"took {_duration(data['seconds'])}.",
        f"Flows: {c['flows'] - c['flows_failed']} of {c['flows']} passed; dark mode on a phone: "
        f"{c['dark_pages_with_violations']} of {c['dark_pages']} pages with low contrast.",
        "",
        "Download the artifact, unzip it and open report.html.",
    ]
    for f in data["flows"]:
        lines.append(
            f"- Flow {f['title']}: {'passed' if f['status'] == 'pass' else 'FAILED'} "
            f"({_duration(f['seconds'])})" + (f": {f['detail']}" if f["status"] == "fail" else "")
        )
    for f in [f for f in data["summary"]["failing_checks"] if f["anchor"][:5] != "flow-"][:40]:
        who = role_label(f["role"]) if f["role"] else "Other"
        lines.append(f"- {who} {f['url'] or '(whole role)'} ({f['width']}): {f['check']}")
    if len(data["summary"]["failing_checks"]) > 40:
        lines.append(f"- and {len(data['summary']['failing_checks']) - 40} more in the report")
    print("\n".join(lines))
    if args.summary:
        args.summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
