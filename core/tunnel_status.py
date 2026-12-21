"""The tunnel connector's software (D-TUNNEL-GUARD, owner 2026-12-20: "There
needs to be a way to keep the Cloudflare tunnel up to date, and auto recover
if it fails to update").

infra/poc/tunnel-guard.sh runs inside the server agent every minute. It
watches cloudflared's health check, puts back the last version that connected
when a new one does not (a "hold"), recreates a stuck connector, and once a
day looks up cloudflared's newest release. The agent merges its report into
``UpdateStatus.host_security`` (``tunnel_*`` keys, stamped ``tunnel_sw_at``).
This module turns that report into the "Tunnel software" health check and the
Tunnel connector card on System administration -> Updates and restarts.

Cloudflare supports a cloudflared release for one year after the newest one
(their downloads page), so the check fails well before that: when the
running version is ``BEHIND_MONTHS`` months older than the newest.
"""

from __future__ import annotations

import datetime
import re

from django.utils import timezone

# Cloudflare drops support a year after a newer release; warn with time to act.
BEHIND_MONTHS = 9
# Not connected for this long counts as a problem (the guard restarts it after
# three minutes; a short blip while a new version starts is not reported).
DOWN_MINUTES = 5

_VERSION = re.compile(r"^(\d{4})\.(\d{1,2})\.(\d{1,3})$")
STATES = {"healthy", "starting", "unchecked", "bad", "absent", "busy", "retrying", "unknown"}
EVENTS = {"updated", "rolled-back", "restarted", "retrying"}


def _version(value) -> str:
    value = str(value or "")
    return value if _VERSION.match(value) else ""


def _key(version: str) -> tuple[int, int, int]:
    m = _VERSION.match(version)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (0, 0, 0)


def months_between(older: str, newer: str) -> int:
    """Whole months from ``older``'s release month to ``newer``'s (CalVer)."""
    a, b = _key(older), _key(newer)
    if not a[0] or not b[0]:
        return 0
    return max(0, (b[0] - a[0]) * 12 + (b[1] - a[1]))


def _when(value) -> datetime.datetime | None:
    raw = str(value or "")
    if not raw.isdigit() or len(raw) > 12:
        return None
    return datetime.datetime.fromtimestamp(int(raw), tz=datetime.UTC)


def _report():
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    if not isinstance(states, dict) or "tunnel_sw" not in states:
        return None, None
    return status, states


def summary(now: datetime.datetime | None = None) -> dict | None:
    """What the guard last reported, checked and in plain words; None when
    no agent has reported it (local development, or an older agent)."""
    from core import host_report

    status, states = _report()
    if states is None:
        return None
    now = now or timezone.now()
    state = str(states.get("tunnel_sw") or "")
    state = state if state in STATES else "unknown"
    running = _version(states.get("tunnel_running"))
    pinned = _version(states.get("tunnel_pinned"))
    held = _version(states.get("tunnel_held"))
    latest = _version(states.get("tunnel_latest"))
    event = str(states.get("tunnel_event") or "")
    event = event if event in EVENTS else ""
    event_a = _version(states.get("tunnel_event_a"))
    event_b = _version(states.get("tunnel_event_b"))
    agent_recent = bool(
        status.agent_seen_at and status.agent_seen_at >= now - datetime.timedelta(minutes=5)
    )
    stale = host_report.stale_minutes(states, "tunnel_sw", now=now)
    bad_since = _when(states.get("tunnel_bad_since"))
    down_minutes = (
        int((now - bad_since).total_seconds() // 60)
        if bad_since and state in ("bad", "absent")
        else 0
    )
    newest = max((v for v in (latest, pinned, running) if v), key=_key, default="")
    behind = months_between(running, newest) if running and newest else 0
    held_at = _when(states.get("tunnel_held_at"))
    retry_on = held_at + datetime.timedelta(days=7) if held and held_at else None
    if event == "updated":
        event_words = f"Updated from {event_a} to {event_b}"
    elif event == "rolled-back":
        event_words = f"{event_a} did not connect; went back to {event_b}"
    elif event == "restarted":
        event_words = f"Restarted the connector{f' ({event_a})' if event_a else ''}"
    elif event == "retrying":
        event_words = f"Tried {event_a} again"
    else:
        event_words = ""
    return {
        "state": state,
        "running": running,
        "pinned": pinned,
        "held": held,
        "latest": latest,
        "behind_months": behind,
        "down_minutes": down_minutes,
        "retry_on": retry_on,
        "event": event,
        "event_words": event_words,
        "event_at": _when(states.get("tunnel_event_at")),
        "latest_at": _when(states.get("tunnel_latest_at")),
        "stale": stale,
        "agent_recent": agent_recent,
    }


def problem(info: dict) -> str | None:
    """The one thing wrong, in plain words (D117: no script or command)."""
    if info["stale"]:
        return (
            f"The server's agent has not reported the tunnel connector for {info['stale']} "
            "minutes: the last report may no longer be true. Open System administration."
        )
    if info["down_minutes"] >= DOWN_MINUTES:
        return (
            f"The tunnel connector has not been connected for {info['down_minutes']} minutes. "
            "The server restarts it by itself and goes back to the last version that "
            "worked if a new one is to blame. If this lasts, check Cloudflare's status page "
            "and the tunnel in the Cloudflare dashboard."
        )
    if info["held"]:
        retry = timezone.localtime(info["retry_on"]) if info["retry_on"] else None
        when = f" on {retry:%b} {retry.day}" if retry else ""
        return (
            f"cloudflared {info['pinned'] or 'from the last update'} did not connect, so the "
            f"server went back to {info['held']}, which works. It tries the new version again"
            f"{when}, or sooner when a newer one comes with an update. Nothing to do unless "
            "this keeps happening."
        )
    if info["behind_months"] >= BEHIND_MONTHS:
        return (
            f"cloudflared {info['running']} is {info['behind_months']} months older than "
            f"{max((info['latest'], info['pinned']), key=_key)}; Cloudflare stops supporting a "
            "version a year after a newer one. Install the newest portal release from "
            "System administration -> Updates and restarts."
        )
    return None


def check():
    """The "Tunnel software" health check: None when not applicable."""
    info = summary()
    if info is None or not info["agent_recent"]:
        return None
    if info["state"] in ("busy", "unknown") and not info["running"]:
        return None
    wrong = problem(info)
    if wrong:
        return False, wrong
    if info["state"] in ("starting", "retrying", "busy"):
        return True, "The tunnel connector is starting"
    if info["state"] in ("bad", "absent"):
        return True, "The tunnel connector is reconnecting"
    newest = f"; newest {info['latest']}" if info["latest"] else ""
    if info["state"] == "unchecked":
        return True, f"cloudflared {info['running']} (health check from its next restart){newest}"
    return True, f"cloudflared {info['running']}, connected{newest}"
