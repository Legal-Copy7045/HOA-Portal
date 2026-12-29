"""Health checks and alerts (Milestone 4).

Each check returns (ok, detail). Details are short and never contain personal
data, URLs, secrets or exception messages. ``alert()`` emails the sysadmins
when a check starts failing, again every few hours while it keeps failing,
and once when it recovers.
"""

from __future__ import annotations

import contextlib
import datetime
import shutil
import socket
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.mail import send_mail
from django.db import connection
from django.utils import timezone

from core.site_name import short_name

REALERT_HOURS = 6
WORKER_STALE_MINUTES = 20
SIGNATURES_STALE_DAYS = 3
ERRORS_PER_HOUR = 20
DISK_FULL_PERCENT = 90
BACKUP_STALE_HOURS = 36
# A successful restore drill (restore-drill.sh records it) proves the backups
# and the key still work; production needs one at least this often (D57).
RESTORE_DRILL_BEAT = "restore_drill"
RESTORE_DRILL_STALE_DAYS = 90
# Files waiting for a malware scan (D57): "stuck" on System status after
# STUCK, a failing health check after ALERT.
SCAN_STUCK_MINUTES = 15
SCAN_ALERT_MINUTES = 30


@dataclass
class Result:
    key: str
    label: str
    ok: bool
    detail: str
    # Not a failure and nobody is emailed, but not working yet either: it waits
    # to be set up (full review 1228 O4: outgoing email on a new portal).
    waiting: bool = False


def _database():
    with connection.cursor() as cur:
        cur.execute("SELECT 1")
    return True, "Responding"


def _worker():
    from core.models import Heartbeat

    beat = Heartbeat.objects.filter(name="worker").first()
    if beat is None:
        return False, "The background worker has not reported yet"
    age = timezone.now() - beat.at
    minutes = int(age.total_seconds() // 60)
    draining = Heartbeat.objects.filter(
        name="worker_drain", at__gte=timezone.now() - datetime.timedelta(minutes=30)
    ).exists()
    if draining and minutes <= 2 * WORKER_STALE_MINUTES:
        return True, f"Last report {minutes} min ago: a restart lets its jobs finish"
    if age > datetime.timedelta(minutes=WORKER_STALE_MINUTES):
        return False, f"No report from the background worker for {minutes} minutes"
    return True, f"Last report {minutes} min ago"


def _disk():
    usage = shutil.disk_usage("/")
    percent = int(usage.used * 100 / usage.total)
    return percent < DISK_FULL_PERCENT, f"{percent}% used"


def _storage():
    name = f"healthcheck/{uuid.uuid4().hex}.txt"
    try:
        saved = default_storage.save(name, ContentFile(b"ok"))
        default_storage.delete(saved)
    except Exception as exc:  # report the store's code only
        response = getattr(exc, "response", None) or {}
        code = (response.get("Error") or {}).get("Code") or type(exc).__name__
        return False, f"Write failed ({code})"
    return True, "Write and delete work"


def scanner_version() -> dict:
    """What the ClamAV daemon says about itself: {"answering", "version",
    "signatures_at" (naive, the daemon's clock)}. Empty values when off or
    silent. Used by the health check and the System status card."""
    out = {"answering": False, "version": "", "signatures_at": None}
    if settings.DOCUMENT_SCANNER != "clamd":
        return out
    host, _, port = settings.DOCUMENT_CLAMD_ADDRESS.partition(":")
    try:
        with socket.create_connection((host, int(port or 3310)), timeout=10) as sock:
            sock.sendall(b"zVERSION\0")
            reply = sock.recv(512).decode(errors="replace").strip("\0\n ")
    except (OSError, ValueError):
        return out
    out["answering"] = True
    # "ClamAV 1.4.2/27850/Tue Nov 25 08:42:01 2026"
    parts = reply.split("/")
    out["version"] = parts[0].replace("ClamAV", "").strip()[:20]
    if len(parts) >= 3:
        with contextlib.suppress(ValueError):
            out["signatures_at"] = datetime.datetime.strptime(
                parts[2].strip(), "%a %b %d %H:%M:%S %Y"
            )
    return out


def _signatures():
    if settings.DOCUMENT_SCANNER != "clamd":
        return False, "Malware scanning is off"
    info = scanner_version()
    if not info["answering"]:
        return False, "The scanner is not answering"
    stamp = info["signatures_at"]
    if stamp is None:
        return True, "Answering (signature date unknown)"
    age = (timezone.now().replace(tzinfo=None) - stamp).days
    if age > SIGNATURES_STALE_DAYS:
        # The scanner loads each download within about 10 minutes, even one
        # that landed while it was starting (B083). Still old means the
        # downloads fail, or the load did not happen and a restart forces it.
        return False, (
            f"Signatures are {age} days old: downloads are failing or were not loaded "
            "(System administration, Restart the server, loads what was downloaded)"
        )
    return True, f"Signatures {age} day(s) old"


def _scan_queue():
    """Files waiting for a malware scan (D57). Only while scanning is on."""
    if settings.DOCUMENT_SCANNER != "clamd":
        return None
    from documents import scan_queue

    files = scan_queue.waiting_files()
    if not files:
        return True, "None waiting"
    oldest = scan_queue.oldest_wait_minutes(files)
    count = f"{len(files)} file{'s' if len(files) != 1 else ''}"
    if oldest > SCAN_ALERT_MINUTES:
        return False, (
            f"{count} cannot be downloaded until scanned; the oldest has waited {oldest} "
            "minutes. Check the Malware scanner line above, then use Scan waiting files now "
            "on System administration"
        )
    return True, f"{count} waiting, the oldest for {oldest} minutes (retried every 10 minutes)"


def _errors():
    from core.errors import window_start
    from core.models import ErrorTally

    total = sum(ErrorTally.objects.filter(hour__gte=window_start()).values_list("count", flat=True))
    return total < ERRORS_PER_HOUR, f"{total} server error(s) in the last hour"


EMAIL_NOT_SET_UP = (
    "Not set up yet: no email service is connected, so no email can go out. "
    "A sysadmin connects one: Keys and connections"
)
# Django's own stand-ins (a developer's console, the tests' memory outbox):
# nothing to set up, and nothing leaves the machine.
_STAND_IN_BACKENDS = ("locmem.EmailBackend", "console.EmailBackend", "dummy.EmailBackend")


def email_set_up() -> bool:
    """Whether the portal has something to send email with (full review 1228 O4):
    the chosen API's keys, or a mail server other than the built-in default. A
    brand-new portal has neither; that is not a failure (nobody is emailed about
    it and the monitored health check stays green), but the pages say so."""
    from django.conf import settings

    from comms import email_api
    from core import credentials
    from core.email import transport_backend

    api = email_api.selected()
    if api is not None:
        return bool(api.config().configured)
    if settings.EMAIL_BACKEND.endswith(_STAND_IN_BACKENDS) or not transport_backend().endswith(
        "smtp.EmailBackend"
    ):
        return True
    return credentials.method_configured(credentials.METHOD_SMTP)


def _email():
    from django.core.cache import cache

    from comms import email_api, email_backup
    from core.email import FAILURE_CACHE_KEY

    api = email_api.selected()
    if api is not None and not api.config().configured:
        return False, api.config().problem
    via = f" (through {api.LABEL})" if api is not None else ""
    failed = cache.get(FAILURE_CACHE_KEY)
    if not failed:
        problem = email_backup.health_problem()
        if problem:
            return False, problem
        if not email_set_up():
            # Green on purpose: a new portal pages nobody. The words, the row's
            # "waiting" mark and the Setup guide's step say it plainly.
            return True, EMAIL_NOT_SET_UP
        return True, f"No send failures in the last day{via}"
    when, kind = failed
    words = email_api.failure_words(kind)
    return (
        False,
        f"Sending failed at {when[:16].replace('T', ' ')} UTC: "
        + (words if words else f"{kind}: check the EMAIL_ settings"),
    )


def last_drill() -> tuple[datetime.datetime | None, int]:
    """When a restore was last proved, and how many days that counts: the restore
    drill, or the recovery test where the board lets it count (D-TEST-IS-DRILL)."""
    from core import dr_test
    from core.models import Heartbeat

    drill = Heartbeat.objects.filter(name=RESTORE_DRILL_BEAT).values_list("at", flat=True).first()
    test = dr_test.as_drill()
    proofs = [(drill, RESTORE_DRILL_STALE_DAYS)] if drill is not None else []
    if test is not None:
        proofs.append((test.recorded_at, dr_test.STALE_DAYS))
    return max(  # the one that counts longest
        proofs,
        key=lambda p: p[0] + datetime.timedelta(days=p[1]),
        default=(None, RESTORE_DRILL_STALE_DAYS),
    )


# What is wrong when the backups check fails, for the board's words (core.failed_work, #830).
NO_BACKUP, NO_OFFSITE, NO_DRILL = "backups", "backups_offsite", "backups_drill"


def backup_trouble() -> str:
    """Which of the three fails the check, "" when none does."""
    return _backup_state()[2]


def _backups():
    return _backup_state()[:2]


def _backup_state() -> tuple[bool, str, str]:
    from core import offsite
    from core.models import Heartbeat

    beats = dict(Heartbeat.objects.filter(name__startswith="backup_").values_list("name", "at"))
    now = timezone.now()
    production = settings.DEPLOYMENT_STAGE == "production"

    def age(name):
        at = beats.get(name)
        return None if at is None else int((now - at).total_seconds() // 3600)

    drill_at, drill_lasts = last_drill()
    drill_days = None if drill_at is None else (now - drill_at).days
    drill_late = drill_at is None or now - drill_at > datetime.timedelta(days=drill_lasts)
    drill = (
        "restore drill never run" if drill_days is None else f"restore drill {drill_days} days ago"
    )

    local = age("backup_local")
    if local is None:
        return False, "No backup has run yet", NO_BACKUP
    if local > BACKUP_STALE_HOURS:
        return False, f"Last backup {local} hours ago", NO_BACKUP
    if not offsite.configured():
        if production:
            return (
                False,
                f"Last backup {local} h ago, but no off-site copy is set up (needed in "
                f"production: Keys and connections, Off-site backups); {drill}",
                NO_OFFSITE,
            )
        return (
            True,
            f"Last backup {local} h ago. Not production-ready: no off-site copy; {drill}",
            "",
        )
    remote = age("backup_offsite")
    if remote is None or remote > BACKUP_STALE_HOURS:
        when = "never" if remote is None else f"{remote} hours ago"
        return False, f"Last backup {local} h ago, but off-site copy {when}", NO_OFFSITE
    lock, unproven = offsite.lock_proof()
    locked = f"lock verified {timezone.localdate(lock):%b %-d}" if lock else "lock not verified"
    if unproven:
        locked += " (the last check could not tell)"
    detail = f"Last backup {local} h ago; off-site {remote} h ago, {locked}; {drill}"
    if production and drill_late:
        return (
            False,
            f"{detail}: a restore drill is needed at least every {drill_lasts} days in production",
            NO_DRILL,
        )
    if drill_late:
        detail += f". Not production-ready: no restore drill in {drill_lasts} days"
    return True, detail, ""


def _bank_feed():
    """Only shown once an account is fed by SimpleFIN (bank_feeds feature,
    D123): set up, not refused, the last sync succeeded, synced lately."""
    from ledger.bankfeeds.feed import health as feed_health

    return feed_health()


def _demo_data():
    """Only shown if demo seeding is on where it must never be (D53)."""
    if settings.SEED_DEMO_ALLOWED and settings.DEPLOYMENT_STAGE == "production":
        return False, "Demo data loading is switched on in production: switch it off now"
    return None


def _usps_tracking():
    from comms.usps_tracking import health

    return health()


def _payments():
    from payments.sync import health

    return health()


def _assessment_posting():
    """Automatic monthly posting (D48): only shown while it is switched on."""
    from ledger.autopost import health

    return health()


def _jobs():
    """Failed, repeatedly retried, hanging and long-waiting background jobs
    (D74, core/job_health.py): task names only."""
    from core import job_health

    return job_health.check()


def _payment_failures():
    """Online payments and automatic payments that failed, payments that did
    not match their checkout, and Stripe not answering (D74): counts only."""
    from payments.failure_alerts import health

    return health()


def _email_delivery():
    from comms.delivery import health

    return health()


def _email_usage():
    from comms.usage import health

    return health()


def _ai_usage():
    """D-AI-USAGE: this month's estimated AI cost against the monthly limit."""
    from core.ai_usage import health

    return health()


def _association_inbox():
    from comms.inbox_reader import health

    return health()


def _bounce_mailbox():
    from comms.bounces import health

    return health()


def _connections():
    from core.growth import connections_check

    return connections_check()


def _storage_growth():
    from core.growth import growth_check

    return growth_check()


LOW_MEMORY_MINUTES = 10


def resources() -> dict | None:
    """The server's memory, swap and load as the VM agent last reported them
    (D39), with figures ready to show; None when there is no recent report."""
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    data = (status.host_resources if status else None) or {}
    if not data.get("mem_total_kb") or not status.agent_seen_at:
        return None
    if status.agent_seen_at < timezone.now() - datetime.timedelta(minutes=5):
        return None
    gib = 1024 * 1024
    total, avail = data["mem_total_kb"], data.get("mem_available_kb", 0)
    swap_used = max(0, data.get("swap_total_kb", 0) - data.get("swap_free_kb", 0))
    low_since = None
    if data.get("low_since"):
        try:
            low_since = datetime.datetime.fromisoformat(str(data["low_since"]))
        except ValueError:
            low_since = None
    return {
        "used_gb": round((total - avail) / gib, 1),
        "total_gb": round(total / gib, 1),
        "available_percent": int(avail * 100 / total),
        "swap_used_mb": swap_used // 1024,
        "swap_total_mb": data.get("swap_total_kb", 0) // 1024,
        "load": [data.get("load1", 0), data.get("load5", 0), data.get("load15", 0)],
        "cpus": data.get("cpus") or 1,
        "low_since": low_since,
    }


def _memory():
    res = resources()
    if res is None:
        return None  # no agent report (not on the VM, or the agent is down)
    detail = (
        f"{res['used_gb']} of {res['total_gb']} GB in use, swap {res['swap_used_mb']} MB, "
        f"load {res['load'][0]} ({res['cpus']} cores)"
    )
    low_since = res["low_since"]
    if low_since is not None:
        minutes = int((timezone.now() - low_since).total_seconds() // 60)
        if minutes >= LOW_MEMORY_MINUTES:
            return False, f"Less than 10% of memory free for {minutes} minutes: {detail}"
    return True, detail


def _tunnel_network():
    """cloudflared is on the tunnel's edge network only (D91, security review
    E3/E9): it must never reach Postgres or the file store. The VM agent
    reports the networks it is attached to besides edge each minute;
    start-portal.sh and update-portal.sh disconnect them. Not applicable
    without a recent report from an agent that knows about it."""
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    if not isinstance(states, dict) or states.get("tunnel") != "running":
        return None
    if not status.agent_seen_at or status.agent_seen_at < timezone.now() - datetime.timedelta(
        minutes=5
    ):
        return None
    from core import host_report

    stale = host_report.stale_minutes(states, "tunnel")
    if stale:
        return False, (
            f"The server's agent has not reported cloudflared's networks for {stale} minutes: "
            "the last report may no longer be true. Open System administration."
        )
    extra = [
        name
        for name in str(states.get("tunnel_extra") or "").split()
        if name.replace("_", "").replace("-", "").replace(".", "").isalnum()
    ][:5]
    if extra:
        return False, (
            f"cloudflared is also on {', '.join(extra)[:200]}: it belongs on the edge network "
            "only. Restart the portal from System administration to put it back on edge alone."
        )
    return True, "cloudflared is on the edge network only"


EGRESS_PROBLEMS = {
    "absent": "is not installed on the server",
    "missing": "rules are not in place",
    "stale": "rules do not match the portal's current networks or settings",
    "no-networks": "covers no portal network",
    "unknown": "could not be read on the server",
}


def _tunnel_software():
    """The tunnel connector's version and health (D-TUNNEL-GUARD): connected,
    not held back from a new version, and not near the end of Cloudflare's
    one-year support (core/tunnel_status.py)."""
    from core import tunnel_status

    return tunnel_status.check()


def _server_updates():
    """The server's own software (D-UPDATES): the guarded weekly update of
    Docker and Falco, Ubuntu's automatic security updates and the service
    images (core/updates_panel.py)."""
    from core import updates_panel

    return updates_panel.check()


def _egress_firewall():
    """The outbound firewall for the containers (D101): the VM agent reports
    hoa-egress-firewall's state each minute (like the tunnel network, D91).
    The containers may reach only public addresses on the HTTPS, mail and IMAP
    ports (and the tunnel's port from edge), never private ranges or cloud
    metadata. Not applicable without a recent report from an agent that knows
    about it (local development, an older agent)."""
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    if not isinstance(states, dict) or "egress" not in states:
        return None
    if not status.agent_seen_at or status.agent_seen_at < timezone.now() - datetime.timedelta(
        minutes=5
    ):
        return None
    from core import host_report

    stale = host_report.stale_minutes(states, "egress")
    if stale:
        # The last report of a step that keeps failing is not the firewall's
        # state now (EXP-003, 0.56.0 review).
        return False, (
            f"The outbound firewall has not been reported for {stale} minutes: the server's "
            "agent stops before it. System administration, Host security, Re-apply "
            "host security repairs it."
        )
    state = str(states.get("egress") or "unknown")
    networks = str(states.get("egress_networks") or "0")
    networks = networks if networks.isdigit() else "0"
    if state == "active":
        return True, (
            f"On for {networks} portal network(s): public HTTPS, mail and IMAP ports only, "
            "never the local network or cloud metadata"
        )
    problem = EGRESS_PROBLEMS.get(state, EGRESS_PROBLEMS["unknown"])
    return False, (
        f"The outbound firewall {problem}. Run System administration -> "
        "Re-apply host security (or System administration, Repair, if the server's agent does not "
        "answer)."
    )


REBOOT_ALERT_HOURS = 24


def _reboot_required():
    """Kernel or security updates wait for a server restart (D136): the
    agent reports /var/run/reboot-required each minute. Fails after 24 hours,
    so the sysadmins are emailed; not applicable without a recent report."""
    from core import browser_ops

    st = browser_ops.reboot_status()
    if not st["reported"]:
        return None
    if not st["needed"]:
        return True, "No restart needed"
    since = st["since"]
    detail = (
        f"Restart needed: kernel or security updates installed "
        f"{timezone.localtime(since):%b %-d} ({st['packages']} packages)"
        if since
        else f"Restart needed ({st['packages']} packages)"
    )
    if st["scheduled"]:
        return True, detail + "; a restart is set for the restart window"
    if since and timezone.now() - since > datetime.timedelta(hours=REBOOT_ALERT_HOURS):
        return (
            False,
            detail + ". System administration, Restart the server (now or in the restart window).",
        )
    return True, detail


def _record_chain():
    """The records integrity chain's last verification (D-CHAIN)."""
    from core import record_chain

    return record_chain.health()


def _dr_test():
    """The quarterly disaster recovery test (D137, core/dr_test.py)."""
    from core import dr_test

    return dr_test.health()


CHECKS = [
    ("database", "Database", _database),
    ("worker", "Background worker", _worker),
    ("disk", "Disk space", _disk),
    ("storage", "File store", _storage),
    ("signatures", "Malware scanner", _signatures),
    ("scan_queue", "Files waiting for a malware scan", _scan_queue),
    ("errors", "Server errors", _errors),
    ("jobs", "Background jobs", _jobs),
    ("email", "Outgoing email", _email),
    ("email_delivery", "Email delivery reports", _email_delivery),
    # 0.87.0: today's and this month's email against the limits (a warning).
    ("email_usage", "Email usage", _email_usage),
    # D-AI-USAGE (owner 2026-12-17): the AI features' estimated monthly cost.
    ("ai_usage", "AI usage", _ai_usage),
    ("bounce_mailbox", "Bounce mailbox", _bounce_mailbox),
    ("inbox", "Association inbox", _association_inbox),
    ("backups", "Backups", _backups),
    ("dr_test", "Disaster recovery test", _dr_test),
    ("record_chain", "Records integrity", _record_chain),
    ("memory", "Server memory", _memory),
    ("tunnel_network", "Tunnel network", _tunnel_network),
    ("tunnel_software", "Tunnel software", _tunnel_software),
    ("server_updates", "Server updates", _server_updates),
    ("egress_firewall", "Outbound firewall", _egress_firewall),
    ("reboot_required", "Server restart", _reboot_required),
    ("connections", "Database connections", _connections),
    ("storage_growth", "Storage growth", _storage_growth),
    ("bank_feed", "Bank feed", _bank_feed),
    ("payments", "Online payments", _payments),
    ("payment_failures", "Payment processing", _payment_failures),
    ("assessment_posting", "Monthly assessment posting", _assessment_posting),
    ("demo_data", "Demo data", _demo_data),
    ("usps_tracking", "USPS tracking", _usps_tracking),
]


# Checks that remember past failures; a sysadmin can clear them once fixed.
CLEARABLE = {"email", "errors", "jobs"}


def clear(key: str) -> None:
    """Forget a sticky failure (System status "Clear"); the next run decides
    again from fresh data. The caller audits it."""
    if key not in CLEARABLE:
        raise ValueError("That check cannot be cleared.")
    if key == "email":
        from comms import email_backup
        from core.email import clear_failure

        clear_failure()
        email_backup.clear()
    elif key == "jobs":
        from core import job_health

        job_health.clear()
    else:
        from core.models import ErrorSignature, ErrorTally

        # Forget the last hours' counts and signatures (no URLs, messages or
        # users in either), so the check and the next email start afresh.
        since = timezone.now() - datetime.timedelta(hours=2)
        ErrorTally.objects.filter(hour__gte=since).delete()
        ErrorSignature.objects.filter(hour__gte=since).delete()


def run_checks() -> list[Result]:
    out = []
    for key, label, fn in CHECKS:
        try:
            result = fn()
            if result is None:  # not applicable here (e.g. nothing connected)
                continue
            ok, detail = result
        except Exception as exc:  # a broken check is itself a failure
            ok, detail = False, f"Check failed ({type(exc).__name__})"
        out.append(Result(key, label, ok, detail, waiting=ok and detail == EMAIL_NOT_SET_UP))
    # Automated provider tests (D107): one check per configured provider,
    # read from the newest stored result (the hourly task runs the tests).
    try:
        from core import provider_checks

        out.extend(provider_checks.health_results())
    except Exception as exc:  # a broken source is itself a failure
        out.append(
            Result(
                "provider_tests", "Provider tests", False, f"Check failed ({type(exc).__name__})"
            )
        )
    return out


def sysadmin_emails() -> list[str]:
    from accounts.models import User
    from core.policy import is_sysadmin

    return [u.email for u in User.objects.filter(is_active=True) if is_sysadmin(u)]


def _error_lines(now) -> list[str]:
    """What the server errors were (D45): the top kinds in the last hour.
    Class names, route names and code locations only."""
    from core.errors import alert_lines

    try:
        return alert_lines(now)
    except Exception as exc:  # the alert itself must still go out
        return [f"  (error list unavailable: {type(exc).__name__})"]


def _job_lines() -> list[str]:
    from core.job_health import alert_lines

    return alert_lines()


def _payment_lines() -> list[str]:
    try:
        from payments.failure_alerts import alert_lines

        return alert_lines()
    except Exception as exc:  # the alert itself must still go out
        return [f"  (payment figures unavailable: {type(exc).__name__})"]


DETAIL_LINES = {"jobs": _job_lines, "payment_failures": _payment_lines}


def _transition(r: Result, state: str) -> None:
    """Keep the change on the incident timeline (D74), append-only."""
    from core import ops_timeline

    word = "Started failing" if state == "problem" else "Recovered"
    ops_timeline.record(
        ops_timeline.check_kind(r.key),
        f"{r.label}: {word}. {r.detail}",
        key=r.key,
        state=state,
    )


def alert(results: list[Result], *, now=None) -> int:
    """Email the sysadmins about changes. Returns the number of emails sent.
    Each start of a failure and each recovery is also kept on the incident
    timeline, as is every alert email (D74).

    News whose email reached nobody because sending failed is sent again on
    the next run: a problem has no ``last_alerted_at`` until its email went,
    and a recovery keeps ``since`` until its own did."""
    from core import ops_timeline
    from core.models import AlertState

    now = now or timezone.now()
    news, states, again = [], [], True
    for r in results:
        state, _ = AlertState.objects.get_or_create(name=r.key)
        if not r.ok:
            due = state.last_alerted_at is None or (
                now - state.last_alerted_at > datetime.timedelta(hours=REALERT_HOURS)
            )
            if not state.failing or due:
                news.append(f"PROBLEM  {r.label}: {r.detail}")
                if r.key == "errors":
                    news.extend(_error_lines(now))
                elif r.key in DETAIL_LINES:
                    news.extend(DETAIL_LINES[r.key]())
                again = again and state.failing and state.last_alerted_at is None
                state.last_alerted_at = now
                states.append(state)
            if not state.failing:
                state.since = now
                _transition(r, "problem")
            state.failing = True
        elif state.failing:
            news.append(f"RECOVERED  {r.label}: {r.detail}")
            again = False
            state.failing, state.since = False, None
            states.append(state)
            _transition(r, "recovered")
        elif state.since is not None:  # recovered, but the email saying so failed
            news.append(f"RECOVERED  {r.label}: {r.detail}")
            state.since = None
            states.append(state)
        state.save()
    if not news:
        return 0
    recipients = sysadmin_emails()
    body = (
        "Portal health report:\n\n"
        + "\n".join(news)
        + f"\n\nDetails: {settings.PORTAL_BASE_URL}/ops/\n\n-- \n{settings.SITE_NAME}"
    )
    subject = f"[{short_name()}] Health: {news[0].split(':')[0].strip()}"
    sent = 0
    from core.email import mail_audience

    with mail_audience(recipients):  # D-SENT-LIST
        for address in recipients:
            sent += send_mail(subject, body, None, [address], fail_silently=True)
    if recipients and not sent:
        for state in states:
            # Only what brings the news back, and only while it is still that news:
            # another run may have noted a recovery meanwhile (#522).
            again_fields = {"last_alerted_at": None} if state.failing else {"since": now}
            AlertState.objects.filter(pk=state.pk, failing=state.failing).update(**again_fields)
        if again:  # the first failure is on the timeline already
            return 0
    headline = news[0].split(":")[0].strip()
    problems = sum(1 for line in news if line.startswith("PROBLEM"))
    recovered = sum(1 for line in news if line.startswith("RECOVERED"))
    ops_timeline.record(
        "alerts",
        f"Health email: {headline}"
        + (f" ({problems} problem(s), {recovered} recovered)" if problems + recovered > 1 else "")
        + ("" if sent else ". It reached nobody (no sysadmin email, or sending failed)"),
        key="health",
        state="info" if sent else "problem",
        count=sent,
    )
    return sent


def record_server_error(now=None) -> None:
    from django.db.models import F

    from core.models import ErrorTally

    hour = (now or timezone.now()).replace(minute=0, second=0, microsecond=0)
    updated = ErrorTally.objects.filter(hour=hour).update(count=F("count") + 1)
    if not updated:
        ErrorTally.objects.get_or_create(hour=hour, defaults={"count": 1})
