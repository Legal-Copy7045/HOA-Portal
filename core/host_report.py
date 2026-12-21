"""How fresh each part of the VM agent's host report is (EXP-003, 0.56.0 review).

infra/poc/portal-agent.sh merges its report into ``UpdateStatus.host_security``
every minute, one section at a time, so a value written by an earlier run
stays until the same section is written again. Each run stamps ``run_at``
(epoch seconds) first and each section stamps its own ``<section>_at`` with
the same value when it is written. A section whose stamp falls behind (a later
step of the agent fails on every run) is stale: its values are the last good
ones, not the server's current state, and System status says so.
"""

from __future__ import annotations

import datetime

# Each reported key and the section stamp written with it.
SECTION_OF = {
    "updates": "services_at",
    "livepatch": "services_at",
    "auditd": "services_at",
    "integrity": "services_at",
    "falco": "services_at",
    "alerts": "services_at",
    "tunnel": "tunnel_at",
    "tunnel_extra": "tunnel_at",
    "tunnel_orphans": "orphans_at",
    "guard_cloudflared": "guard_at",
    "guard_clamav": "guard_at",
    "guard_postgres": "guard_at",
    "guard_seaweedfs": "guard_at",
    "hostpkg_engine": "hostpkg_at",
    "hostpkg_compose": "hostpkg_at",
    "hostpkg_containerd": "hostpkg_at",
    "hostpkg_buildx": "hostpkg_at",
    "hostpkg_falco": "hostpkg_at",
    "hostpkg_ubuntu": "hostpkg_at",
    "reboot": "patching_at",
    "reboot_since": "patching_at",
    "reboot_pkgs": "patching_at",
    "pro": "patching_at",
    "livepatch_state": "patching_at",
    "kernel_patch": "patching_at",
    "egress": "egress_at",
    "egress_networks": "egress_at",
}
# The agent writes every section within a run, once a minute; a stamp this far
# behind means the section's step has not succeeded for several runs.
STALE_MINUTES = 10


def _epoch(states: dict, key: str) -> datetime.datetime | None:
    raw = str(states.get(key) or "")
    if not raw.isdigit():
        return None
    return datetime.datetime.fromtimestamp(int(raw), tz=datetime.UTC)


def stale_minutes(states, key: str, now: datetime.datetime | None = None) -> int | None:
    """Minutes since ``key``'s section was last reported when that is too long
    ago, else None (fresh, or a report from an agent that stamps nothing).
    A section never stamped since the agent began stamping counts from then."""
    from django.utils import timezone

    if not isinstance(states, dict):
        return None
    run_at = _epoch(states, "run_at")
    if run_at is None:  # an older agent: no stamps to judge by
        return None
    now = now or timezone.now()
    section = SECTION_OF.get(key)
    if section is None:
        return None
    stamp = _epoch(states, section) or _epoch(states, "reports_since") or run_at
    age = now - stamp
    if age <= datetime.timedelta(minutes=STALE_MINUTES):
        return None
    return int(age.total_seconds() // 60)


def stale_words(minutes: int, value: str) -> str:
    """A stale value as System status shows it."""
    shown = f": last reported {value[:20]}" if value else ""
    return f"stale, not reported for {minutes} min{shown}"
