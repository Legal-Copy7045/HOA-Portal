"""The Updates panel on System administration -> Updates and restarts
(D-UPDATES, owner 2026-12-21: "is there anything else we should be checking
for to keep updated?").

One row per piece of the server's software: what runs now, when it last
changed and whether that went well. Read from what the server agent merges
into ``UpdateStatus.host_security`` each minute:

- ``guard_<service>`` (infra/poc/image-guard.sh): the pinned service images
  (the tunnel connector, the malware scanner, the database, the file store),
  which arrive with portal releases; cloudflared and ClamAV go back to the
  last image that worked by themselves, Postgres and the file store are
  watched only;
- ``hostpkg_<component>`` (infra/poc/host-updates.sh): Docker Engine,
  Compose, containerd, Buildx and Falco, updated by a guarded weekly run
  that puts the old versions back when the portal does not come back healthy;
  ``hostpkg_ubuntu``: Ubuntu's own automatic security updates.

The "Server updates" health check fails while the last weekly run had to go
back or failed, the weekly run has stopped, Ubuntu's automatic updates have
stopped, or a service image was held back or is unhealthy since an update.
"""

from __future__ import annotations

import datetime
import re

from django.conf import settings
from django.utils import timezone

_TAG = re.compile(r"^[A-Za-z0-9.:~+-]{1,40}$")
GUARDED = (
    ("cloudflared", "Tunnel connector", "cloudflared", "release"),
    ("clamav", "Malware scanner", "ClamAV", "release"),
    ("postgres", "Database", "PostgreSQL", "release"),
    ("seaweedfs", "File store", "SeaweedFS", "release"),
)
HOST = (
    ("engine", "Container engine", "weekly"),
    ("compose", "Compose", "weekly"),
    ("containerd", "containerd", "weekly"),
    ("buildx", "Buildx", "weekly"),
    ("falco", "Intrusion monitoring (Falco)", "weekly"),
)
GUARD_STATES = {"healthy", "starting", "unchecked", "bad", "absent", "busy", "retrying", "unknown"}
HOST_RESULTS = {"updated", "rolled-back", "failed"}
RUN_RESULTS = {
    "current",
    "updated",
    "updated-unchecked",
    "rolled-back",
    "failed",
    "busy",
    "skipped-unhealthy",
    "failed-download",
    "not-managed",
    "waiting",
    "paused",
}
# The weekly run is late after this long (a week plus a margin).
WEEKLY_LATE_DAYS = 15
# Ubuntu's daily automatic updates are late after this long.
UBUNTU_LATE_DAYS = 3
# A watched service unhealthy this soon after an update points at the update.
AFTER_UPDATE = datetime.timedelta(days=1)


def _tag(value) -> str:
    value = str(value or "")
    return value if _TAG.match(value) else ""


def _when(value) -> datetime.datetime | None:
    raw = str(value or "")
    # Up to the year 2100: a longer number would fail the whole page (#419 BUG-001).
    if not raw.isdigit() or len(raw) > 12 or int(raw) > 4_102_444_800:
        return None
    return datetime.datetime.fromtimestamp(int(raw), tz=datetime.UTC)


def _states():
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    if not isinstance(states, dict):
        return None, {}
    return status, states


def _guard_row(key, name, software, how, g: dict, now) -> dict:
    state = str(g.get("state") or "")
    state = state if state in GUARD_STATES else "unknown"
    running, pinned, held = _tag(g.get("running")), _tag(g.get("pinned")), _tag(g.get("held"))
    event = str(g.get("event") or "")
    a, b = _tag(g.get("event_a")), _tag(g.get("event_b"))
    event_at = _when(g.get("event_at"))
    if event == "updated":
        change = f"Updated from {a} to {b}"
    elif event == "rolled-back":
        change = f"{a} was not healthy; went back to {b}"
    elif event == "restarted":
        change = "Restarted"
    elif event == "retrying":
        change = f"Tried {a} again"
    else:
        change, event_at = "", None
    problem = ""
    if held:
        problem = f"Held back: {pinned or 'the new version'} was not healthy, so {held} runs"
    elif state in ("bad", "absent"):
        bad_since = _when(g.get("bad_since"))
        if bad_since and now - bad_since >= datetime.timedelta(minutes=5):
            problem = "Not healthy"
            if event == "updated" and event_at and now - event_at <= AFTER_UPDATE:
                problem = f"Not healthy since the update to {b}"
    return {
        "key": key,
        "name": name,
        "software": software,
        "version": running or pinned,
        "pinned": pinned,
        "how": how,
        "change": change,
        "change_at": event_at,
        "problem": problem,
        "tone": "danger" if problem and not held else ("warning" if held else "success"),
        "word": "Held back" if held else ("Problem" if problem else "OK"),
    }


def _host_row(key, name, how, h: dict, now) -> dict:
    version = _tag(h.get("version"))
    result = str(h.get("result") or "")
    result = result if result in HOST_RESULTS else ""
    a, b = _tag(h.get("from")), _tag(h.get("to"))
    at = _when(h.get("at"))
    if result == "updated":
        change = f"Updated from {a} to {b}"
    elif result == "rolled-back":
        change = f"{a} did not work; went back to {b}"
    elif result == "failed":
        change = f"Update to {b} failed and could not be undone"
    else:
        change, at = "", None
    run = str(h.get("run") or "")
    run = run if run in RUN_RESULTS else ""
    run_at = _when(h.get("run_at"))
    problem = ""
    # Needs a person until a later run really checked the server (updated, or
    # found everything current): busy or skipped runs never clear it.
    attention = str(h.get("attention") or "")
    attention = attention if attention in ATTENTION_WORDS else ""
    if attention and result == attention:
        problem = change
    return {
        "attention": attention,
        "key": key,
        "name": name,
        "software": "",
        "version": version,
        "pinned": "",
        "how": how,
        "change": change,
        "change_at": at,
        "problem": problem,
        "tone": "danger" if problem else "success",
        "word": "Problem" if problem else "OK",
        "run": run,
        "run_at": run_at,
        "timer": str(h.get("timer") or ""),
    }


# When the report doesn't say which part of the server the failed run was on.
ATTENTION_WORDS = {
    "failed": "An update failed and could not be undone",
    "rolled-back": "An update did not work and was undone",
}


def panel(now: datetime.datetime | None = None, states: dict | None = None) -> dict | None:
    """The panel's rows and the weekly run, or None before any report. ``states``:
    the agent's report when the caller already read it (one query fewer)."""
    now = now or timezone.now()
    if states is None:
        _status, states = _states()
    if not any(str(k).startswith(("guard_", "hostpkg_")) for k in states):
        return None
    rows = [
        {
            "key": "portal",
            "name": "Portal",
            "software": "",
            "version": settings.APP_RELEASE,
            "pinned": "",
            "how": "release",
            "change": "",
            "change_at": None,
            "problem": "",
            "tone": "success",
            "word": "OK",
        }
    ]
    for key, name, software, how in GUARDED:
        g = states.get(f"guard_{key}")
        # No container at all for a watched service (the file store on R2): not here.
        if isinstance(g, dict) and not (
            key in ("postgres", "seaweedfs") and g.get("state") == "absent" and not g.get("running")
        ):
            rows.append(_guard_row(key, name, software, how, g, now))
    run = None
    run_at = None
    timer = ""
    for key, name, how in HOST:
        h = states.get(f"hostpkg_{key}")
        if isinstance(h, dict):
            row = _host_row(key, name, how, h, now)
            rows.append(row)
            run, run_at = row["run"] or run, row["run_at"] or run_at
            timer = timer or row["timer"]
    # The run's attention is on every part's report: only the part that failed shows it, or
    # the first one when none says so (#419 SIR-502, BUG-002).
    flagged = [r for r in rows if r.get("attention")]
    if flagged and not any(r["problem"] for r in flagged):
        first = flagged[0]
        first.update(problem=ATTENTION_WORDS[first["attention"]], tone="danger", word="Problem")
    ubuntu = states.get("hostpkg_ubuntu")
    ubuntu_row = None
    if isinstance(ubuntu, dict):
        last = _when(ubuntu.get("at"))
        security = str(ubuntu.get("security") or "")
        pending = str(ubuntu.get("pending") or "")
        # The agent's figure is every update waiting, the security ones too (#419 SIR-503).
        counted = pending.isdigit() and security.isdigit()
        others = int(pending) - int(security) if counted else 0
        problem = ""
        if last and now - last > datetime.timedelta(days=UBUNTU_LATE_DAYS):
            problem = f"Automatic security updates have not run for {(now - last).days} days"
        elif last is None:
            problem = "No record of automatic security updates running here"  # #419 SIR-001
        ubuntu_row = {
            "key": "ubuntu",
            "name": "Ubuntu security updates",
            "software": "",
            "version": _tag(ubuntu.get("version")),
            "pinned": "",
            "how": "daily",
            "change": (
                f"{security} security update{'s' if security != '1' else ''} waiting"
                if security.isdigit() and security != "0"
                else ("Nothing waiting" if security == "0" else "")
            )
            + (
                f" ({others} other update{'s' if others != 1 else ''} not installed)"
                if others > 0
                else ""
            ),
            "change_at": last,
            "problem": problem,
            "tone": "danger" if problem else "success",
            "word": "Problem" if problem else "OK",
        }
        rows.append(ubuntu_row)
    weekly_late = bool(run_at and now - run_at > datetime.timedelta(days=WEEKLY_LATE_DAYS))
    # Docker is managed here but the weekly timer is missing (the agent puts it
    # back within a minute, so this lasting means it cannot).
    timer_missing = any(r["key"] == "engine" for r in rows) and timer not in (
        "enabled",
        "paused",
        "",
    )
    return {
        "timer_missing": timer_missing,
        "paused": timer == "paused",
        "rows": rows,
        "run": run,
        "run_at": run_at,
        "weekly_late": weekly_late,
        "problems": [r for r in rows if r["problem"]],
    }


RUN_WORDS = {
    "waiting": "waiting for the first Sunday night",
    "paused": "paused on the server",
    "current": "everything was current",
    "updated": "updated and checked",
    "updated-unchecked": "updated; the tunnel could not be checked during an outage at Cloudflare",
    "rolled-back": "an update did not work and was undone",
    "failed": "an update failed and could not be undone",
    "busy": "the server was busy; trying next week",
    "skipped-unhealthy": "skipped: the portal was not healthy",
    "failed-download": "the package lists could not be downloaded",
    "not-managed": "the container engine here is not installed from its maker's packages",
}


def check():
    """The "Server updates" health check; None before any report."""
    from core import host_report

    status, states = _states()
    info = panel(states=states)
    if info is None or not status or not status.agent_seen_at:
        return None
    if status.agent_seen_at < timezone.now() - datetime.timedelta(minutes=5):
        return None
    for key in ("guard_cloudflared", "hostpkg_engine"):
        stale = host_report.stale_minutes(states, key)
        if stale:
            return False, (
                f"The server's agent has not reported its software for {stale} minutes: "
                "the last report may no longer be true. Open System administration."
            )
    # The tunnel has its own check (Tunnel software); the others are here.
    problems = [r for r in info["problems"] if r["key"] != "cloudflared"]
    if problems:
        first = problems[0]
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        return False, f"{first['name']}: {first['problem']}{more}. See Updates and restarts."
    if info["timer_missing"]:
        return False, (
            "The weekly update of the container engine and intrusion monitoring is not set up on "
            "the server, and the server could not set it up again by itself. Use Repair "
            "(System administration), or ask whoever manages the server."
        )
    if info["paused"]:
        return False, (
            "The weekly update of the container engine and intrusion monitoring is paused on the "
            "server (the file /etc/hoa-portal/host-updates-paused). Whoever paused it removes "
            "that file to go on."
        )
    if info["weekly_late"]:
        return False, (
            "The weekly update of the container engine and intrusion monitoring has not run for "
            "over two weeks. Use Repair (System administration), or ask whoever manages the "
            "server."
        )
    if info["run"] in ("failed-download",):
        return False, "The weekly update could not download the package lists. It tries next week."
    words = RUN_WORDS.get(info["run"] or "", "")
    return True, f"{len(info['rows'])} components current" + (
        f"; last weekly run: {words}" if words else ""
    )
