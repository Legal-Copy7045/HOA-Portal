"""Server tasks (Admin -> Server tasks, decision D36).

Reusable host operations (a backup, a restore drill, the off-site lock check,
re-applying host security, the health checks) are started in the portal and
run by the VM agent from a fixed allowlist. The web app never touches the
host: it only inserts a ``core.HostTask`` row naming one of the kinds below.
The agent (infra/poc/portal-agent.sh with infra/poc/host-tasks.sh) maps the
kind to a fixed command with a bash ``case``; nothing else from the database
reaches a command line, except the dataset of a demo reseed (D53), which the
agent accepts only as a plain name ([a-z_]) the portal's own seed_demo lists,
and the backup point of a real restore (D98), which the agent accepts only as
``local:<stamp>`` or ``offsite:<stamp>`` naming a backup that really exists.
Results come back as a state and a short summary; the requester and the
sysadmins are emailed each result (``core.task_mail``).
"""

from __future__ import annotations

import datetime
import logging
import re
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from core import policy
from core.models import HostTask

logger = logging.getLogger(__name__)

Kind = HostTask.Kind
State = HostTask.State

# How long the agent may take to notice a request (it runs every minute).
AGENT_STALE = datetime.timedelta(minutes=5)

# Show the last update log (0.80.0): how long its text is kept, and the most
# the page shows (the agent sends at most 200 lines of 300 characters).
UPDATE_LOG_KEEP_DAYS = 7
UPDATE_LOG_KEEP = datetime.timedelta(days=UPDATE_LOG_KEEP_DAYS)
UPDATE_LOG_MAX_CHARS = 200 * 301

# Reseeding (D53): the word typed to confirm, and what the person is told.
RESEED_WORD = "RESEED"
# A reseed keeps the configuration and resets the data (D-RESEED, core/keep_config.py).
RESEED_KEPT = (
    "Kept: real logins (yours and other non-demo logins) with their sign-in holds, the "
    "keys in use on Keys and connections, the Testers list, community and letter settings, "
    "governing rules, optional features, the security level and setup mode, the books' "
    "structure (chart of accounts, bank accounts and their funds, categories and coding "
    "rules) and the server settings (backup schedule, file storage)."
)
RESEED_RESET = (
    "Replaced by fictional data: homes, people, owner accounts and payments (the demo sets "
    "its own monthly charge), the books' entries and opening balances, requests, ARC, "
    "violations, votes, meetings, documents and files, and the activity log. Key changes "
    "and other changes still waiting for the board are dropped (propose them again), and "
    "bank accounts read from a bank must be linked again on Bank connections. With Stripe in "
    "test mode, differences with Stripe about test payments made before the reset are closed "
    "automatically; never with live keys."
)
RESEED_TIME = "It takes about 10\u201320 minutes; the portal is unavailable meanwhile."
RESEED_CONFIRM_TEXT = f"{RESEED_RESET} {RESEED_KEPT} A backup is taken first. {RESEED_TIME}"


# Restarting the portal (D91): started only from its own confirmation page
# (System status -> Restart the portal), which sends this fixed value; at most
# once every RESTART_COOLDOWN, and like every task one at a time.
RESTART_CONFIRM_VALUE = "restart"
RESTART_COOLDOWN = datetime.timedelta(minutes=10)
RESTART_CONFIRM_TEXT = (
    "The portal's web server and background worker are stopped and started again "
    "(with both compose files, so the tunnel keeps reaching the site). Everyone is "
    "unavailable for up to a minute; anything being typed into a form at that moment "
    "may need to be sent again. The database, files and scanner keep "
    "running, and the tunnel too, unless a newer connector is waiting to start. A background "
    "job that is running finishes first, so the restart can take a few minutes longer."
)


# Restoring from a backup (D98): started only from Backups -> Restore from a
# backup, with a listed backup point, this word typed exactly, and a fresh
# passkey or authenticator check (core/fresh_mfa.py, never a password or an
# emailed code).
RESTORE_WORD = "RESTORE"
RESTORE_CONFIRM_TEXT = (
    "First a safety backup of the portal as it is now is taken (kept, not removed "
    "after 14 days). Then the portal stops, its database and files are replaced by "
    "the chosen backup, it is brought up to the installed release, and it starts "
    "again: several minutes without the portal. Everything entered after that backup "
    "(payments recorded, votes, documents, the audit log) is no longer in the portal; "
    "it stays in the safety backup. Logins, passkeys and authenticator apps are the "
    "ones in the backup, and everyone signs in again. Service keys on Keys and "
    "connections go back to what they were then. If anything fails, the server puts "
    "the safety backup back."
)


# The test box (D132): the masked copy. Both are guarded server tasks
# (core/guarded_tasks.py) started from Server tasks -> Test box; sending
# waits for a board member who did not ask (D136 approvals).
REFRESH_WORD = "REFRESH"
SEND_WORD = "SEND"


class HostTaskRefused(Exception):
    """A request the portal will not pass on (shown to the person as is)."""


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    label: str
    description: str
    confirm: str
    offsite_only: bool = False
    # reseed_demo (D53): offered only where demo data is allowed, takes a
    # dataset from the registry and the typed confirmation word.
    demo_only: bool = False
    # Started from its own page (a URL name) after a confirmation step, never
    # with the plain Start button (restart_app, D91).
    own_page: str = ""
    # The test box (D132): offered only on production, or only on the test box.
    production_only: bool = False
    test_only: bool = False
    # D178: only on a POC install that is not the test box.
    poc_only: bool = False
    # D198: only off the production stage (core.release_preview.offered).
    preview_only: bool = False


TASKS = [
    TaskSpec(
        Kind.PRUNE_BACKUPS,
        "Remove old backups",
        "Removes backups the retention counts on Backup schedule no longer keep, on the "
        "server and in the off-site bucket. Never the newest backup, a safety backup or "
        "one made under a legal hold. Runs by itself after each backup.",
        "Remove old backups now? Only ones the retention counts no longer keep go.",
    ),
    TaskSpec(
        Kind.RESTORE_DRILL,
        "Restore drill",
        "Loads the newest backup into a throwaway copy of the portal and checks it. "
        "The live portal is not touched.",
        "Run a restore drill now? It uses extra memory on the server for a few minutes; "
        "the site stays up.",
    ),
    TaskSpec(
        Kind.RESTORE_DRILL_OFFSITE,
        "Restore drill from the off-site copy",
        "Downloads the newest off-site backup, checks it was not altered, and restores it "
        "into a throwaway copy.",
        "Run a restore drill from the off-site copy now? It downloads the backup and uses "
        "extra memory for a few minutes; the site stays up.",
        offsite_only=True,
    ),
    TaskSpec(
        Kind.OFFSITE_LOCK_CHECK,
        "Check the off-site lock",
        "Proves the off-site bucket refuses to delete backups (a tiny probe file stays "
        "there until the lock expires).",
        "Check the off-site lock now? It uploads a tiny probe file that cannot be deleted "
        "for 90 days.",
        offsite_only=True,
    ),
    TaskSpec(
        Kind.HARDEN_HOST,
        "Re-apply host security",
        "Re-runs the host hardening (security updates, audit log, file integrity check, "
        "Falco, the outbound firewall for the containers). Safe to repeat.",
        "Re-apply host security now? It installs any missing pieces and restarts those "
        "services; takes a few minutes; the site stays up.",
    ),
    TaskSpec(
        Kind.HEALTH_CHECK,
        "Run the health checks",
        "Runs every health check now and emails the sysadmins about anything that changed.",
        "Run the health checks now? Sysadmins are emailed about any change.",
    ),
    TaskSpec(
        Kind.RESEED_DEMO,
        "Reseed with demo data",
        "Replaces the community's data with a fictional demo dataset, after taking a "
        "backup. Real logins and the configuration (saved keys, Testers, settings) are "
        "kept. About 10\u201320 minutes; the portal is unavailable meanwhile. Only on a demo "
        "or test portal; started from Settings -> Demo data.",
        RESEED_CONFIRM_TEXT,
        demo_only=True,
    ),
    TaskSpec(
        Kind.RESTART_APP,
        "Restart the portal",
        "Stops and starts the web server and the background worker, for example after a "
        "setting changed on the server. Started from System administration, after a confirmation.",
        RESTART_CONFIRM_TEXT,
        own_page="system_restart",
    ),
    TaskSpec(
        Kind.RESTORE_BACKUP,
        "Restore from a backup",
        "Replaces the portal's database and files with a backup point you choose, after "
        "a safety backup of the current state. Started from Backups, after you type "
        f"{RESTORE_WORD} and confirm with your passkey or authenticator app.",
        RESTORE_CONFIRM_TEXT,
        own_page="backup_restore",
    ),
    TaskSpec(
        Kind.TEST_ALERT,
        "Send a test alert",
        "The server sends a harmless test alert through its own host-security alert path "
        "to every sysadmin, proving server, portal and email work together. At most once "
        "every 10 minutes.",
        "Send a test alert to the sysadmins now?",
    ),
    TaskSpec(
        Kind.FREE_DISK,
        "Free disk space",
        "Removes what earlier updates left behind on the server: older copies of the "
        "portal's program (the one running and the one before it are kept, for going "
        "back) and the build cache beyond 2 GB. Runs by itself after every update. Never "
        "touches the database, uploaded files or backups. Shows how much space it freed.",
        "Free disk space now? Only leftovers of earlier updates go; the portal keeps running.",
    ),
    TaskSpec(
        Kind.UPDATE_LOG,
        "Show the last update log",
        "Shows what the server wrote while it ran the latest update, for example why an "
        "install stopped. Read-only: nothing on the server changes. Email addresses and "
        "anything that looks like a key or password are hidden before it leaves the "
        f"server, and the text is cleared after {UPDATE_LOG_KEEP_DAYS} days.",
        "Fetch the last update log from the server now?",
        own_page="server_update_log",
    ),
]

TEST_ALERT_COOLDOWN = datetime.timedelta(minutes=10)


def last_update_log() -> HostTask | None:
    return HostTask.objects.filter(kind=Kind.UPDATE_LOG).select_related("requested_by").first()


def update_log_text(task: HostTask | None, now=None) -> str:
    """The log text to show: cleaned again here (the agent cleaned it on the
    server), and nothing once it has expired."""
    if task is None or task.state != State.SUCCEEDED or update_log_expired(task, now):
        return ""
    from core.log_clean import clean_text

    # The server's own rules again (core/log_clean.py, the same block as
    # update_log.py), not only the control-character strip (0.80.0 R-3).
    return clean_text(clean(task.output_tail, UPDATE_LOG_MAX_CHARS), UPDATE_LOG_MAX_CHARS)


def update_log_expired(task: HostTask, now=None) -> bool:
    finished = task.finished_at or task.requested_at
    return finished < (now or timezone.now()) - UPDATE_LOG_KEEP


def expire_update_logs(now=None) -> int:
    """Clear the text of update logs fetched more than UPDATE_LOG_KEEP ago
    (the row, its state and summary stay as the history). Hourly."""
    cutoff = (now or timezone.now()) - UPDATE_LOG_KEEP
    return (
        HostTask.objects.filter(kind=Kind.UPDATE_LOG, finished_at__lt=cutoff)
        .exclude(output_tail="")
        .update(output_tail="")
    )


def _guarded_specs() -> list[TaskSpec]:
    # Server set-up from the browser (D136): each from its own page, after
    # a fresh second factor and, for the server's secrets, a board member's
    # approval (core/browser_ops.py).
    from core import guarded_tasks

    return [
        TaskSpec(
            g.kind,
            g.label,
            g.effect,
            g.effect,
            own_page=guarded_tasks.page_for(g.kind),
            production_only=g.production_only,
            test_only=g.test_only,
            poc_only=g.poc_only,
            preview_only=g.preview_only,
        )
        for g in guarded_tasks.GUARDED.values()
    ]


_GUARDED_SPECS = _guarded_specs()
# Back up now leads the list, where Take a backup was (0.52.0).
TASKS = (
    [g for g in _GUARDED_SPECS if g.kind == Kind.BACKUP]
    + TASKS
    + [g for g in _GUARDED_SPECS if g.kind != Kind.BACKUP]
)
BY_KIND = {spec.kind: spec for spec in TASKS}


def offered() -> list[TaskSpec]:
    """The tasks this server offers (off-site ones only once it is set up,
    the demo reseed only where demo data is allowed)."""
    from core import demo_reseed, environment, offsite

    has_offsite = offsite.configured()
    demo = demo_reseed.allowed()
    test = environment.is_test()
    from core import make_production

    poc = make_production.offered()
    from core import release_preview

    preview = release_preview.offered()
    return [
        spec
        for spec in TASKS
        if (has_offsite or not spec.offsite_only)
        and (demo or not spec.demo_only)
        and not (spec.production_only and test)
        and not (spec.test_only and not test)
        and (poc or not spec.poc_only)
        and (preview or not spec.preview_only)
    ]


def current() -> HostTask | None:
    return HostTask.objects.filter(state__in=HostTask.ACTIVE).order_by("requested_at").first()


def status_row():
    """The update agent's status row (or None), read once per page drawn
    (``core.request_cache``): the dashboard's agent check and the release
    count in My items share it (0.99.0)."""
    from core import request_cache
    from core.models import UpdateStatus

    return request_cache.remember(
        "update_status_row", lambda: UpdateStatus.objects.filter(pk=1).first()
    )


def agent_seen():
    """When the VM agent last ran, or None (not installed / no row yet)."""
    row = status_row()
    return row.agent_seen_at if row is not None else None


def agent_ok(now=None) -> bool:
    seen = agent_seen()
    return bool(seen and seen > (now or timezone.now()) - AGENT_STALE)


def request_task(
    actor,
    kind: str,
    *,
    request=None,
    dataset: str = "",
    confirmation: str = "",
    attach_requester: bool = False,
    backup: str = "",
    run_after=None,
) -> HostTask:
    """Ask the VM agent to run one allowlisted task. Sysadmins only; one at a
    time. Audited (``system.task_requested`` with the kind, and the dataset
    for a reseed). A reseed needs demo data allowed here, a dataset from the
    registry and the word RESEED typed (D53). ``run_after``: a restart of the portal set
    for the restart window; the agent starts it then (D-JOB-TIMES)."""
    from audit.services import record_event
    from core import demo_mode, demo_reseed

    # Never while demo-switched (D97; review fixes 0.45.0, EXP-001): the
    # service refuses itself, behind the page and the policy.
    demo_mode.refuse_switched(request, error=HostTaskRefused)
    policy.require(actor, "system.run_task")
    from core.guarded_tasks import GUARDED

    if kind in GUARDED:
        # Never through the plain Start button: its own page asks for the
        # second factor, the confirmation and the board's approval (D136).
        raise HostTaskRefused("Start this from its own page.")
    if kind not in {spec.kind for spec in offered()}:
        raise HostTaskRefused("That task is not offered on this server.")
    if kind == Kind.RESEED_DEMO:
        demo_reseed.check_request(dataset, confirmation)
        attach_requester = attach_requester is True
    else:
        dataset, attach_requester = "", False
    if kind == Kind.RESTART_APP:
        check_restart(confirmation)
        if HostTask.objects.filter(kind=kind, state=State.SCHEDULED).exists():
            raise HostTaskRefused("A restart is already set for the restart window.")
    elif run_after is not None:
        raise HostTaskRefused("Only a restart waits for the restart window.")
    if kind == Kind.TEST_ALERT:
        last = HostTask.objects.filter(kind=Kind.TEST_ALERT).first()
        if last and last.requested_at > timezone.now() - TEST_ALERT_COOLDOWN:
            raise HostTaskRefused(
                "A test alert was sent a few minutes ago; send another in 10 minutes."
            )
    if kind == Kind.RESTORE_BACKUP:
        check_restore(request, backup, confirmation)
    else:
        backup = ""
    waiting = current() or HostTask.objects.filter(state=State.SEALING).first()
    if waiting is not None and run_after is None:
        raise HostTaskRefused(
            f"“{BY_KIND[waiting.kind].label if waiting.kind in BY_KIND else 'A task'}” is "
            "already waiting or running. Start another once it has finished."
        )
    # D-KEYS (2026-12-02): web cannot open the saved Ubuntu Pro token; the
    # worker seals it for the agent and then requests the task.
    sealing = kind == Kind.HARDEN_HOST and pro_token_saved()
    try:
        with transaction.atomic():
            if run_after is not None:
                run_after = window_start(kind)
            task = HostTask.objects.create(
                kind=kind,
                requested_by=actor,
                requested_by_user_id=getattr(actor, "pk", None),
                dataset=dataset,
                attach_requester=attach_requester,
                backup=backup,
                state=(
                    State.SEALING
                    if sealing
                    else State.SCHEDULED
                    if run_after is not None
                    else State.REQUESTED
                ),
                run_after=run_after,
            )
            if sealing:
                queue_pro_token(task)
    except IntegrityError as exc:  # another request got in first
        raise HostTaskRefused(
            "Another server task is already waiting or running. Try again once it has finished."
        ) from exc
    metadata = {"kind": kind}
    if dataset:
        metadata["dataset"] = dataset
        metadata["attach_requester"] = attach_requester
    if backup:
        metadata["backup"] = backup
    if run_after is not None:
        metadata["when"] = "restart window"
    record_event("system.task_requested", actor=actor, request=request, metadata=metadata)
    if kind == Kind.RESTORE_BACKUP:
        from core import task_mail

        task_mail.restore_requested(task)
    return task


# --- The Ubuntu Pro token, sealed for the agent by the worker (D136, D-KEYS) -------------
#
# "Turn on Livepatch" and Re-apply host security hand the token saved on Keys
# and connections to the agent, sealed for its own key. Since 2026-12-02 the
# token is opened by the background worker alone: web creates the task as
# "sealing" (the agent never claims it in that state) and queues
# ``core.tasks.seal_pro_token`` with the task's id only; the worker seals the
# token into the task and requests it.

SEALING_MINUTES = 30  # a task the worker did not hand over by then lapses


def pro_token_saved() -> bool:
    from core import credentials

    return credentials.is_set("UBUNTU_PRO_TOKEN")


def queue_pro_token(task: HostTask) -> None:
    """After the commit, ask the worker to seal the token into ``task``."""
    task_id = task.pk

    def queue():
        from core.tasks import seal_pro_token

        seal_pro_token.defer(task_id=task_id)

    transaction.on_commit(queue)


def _end_sealing(task_id: int, summary: str) -> None:
    HostTask.objects.filter(pk=task_id, state=State.SEALING).update(
        state=State.FAILED, finished_at=timezone.now(), sealed_input="", summary=summary[:500]
    )


def seal_pro_token(task_id: int) -> bool:
    """The worker's side: seal the saved token for the agent into the task
    and request it. Without a token (or the agent's key, or when the key in
    the database is not the one the agent wrote on the host: EXP-001), Turn
    on Livepatch fails with words; Re-apply host security goes ahead without
    it, as before. Returns whether the task was requested."""
    from core import agent_seal, credentials

    credentials.forget()  # the token as saved now
    task = HostTask.objects.filter(pk=task_id, state=State.SEALING).first()
    if task is None:
        return False
    token = credentials.get("UBUNTU_PRO_TOKEN") or ""
    sealed, problem = "", ""
    if not token:
        problem = "No Ubuntu Pro token is saved on Keys and connections now."
    else:
        try:
            # Only to the key the agent wrote on the host (EXP-001), never
            # to one web could have put in the database.
            sealed = agent_seal.seal_pinned(token, purpose=task.kind)
        except agent_seal.SealError as exc:
            problem = str(exc)
    if not sealed and task.kind == Kind.LIVEPATCH_ON:
        _end_sealing(task_id, f"Not run: {problem}")
        return False
    try:
        with transaction.atomic():
            locked = HostTask.objects.select_for_update().filter(pk=task_id).first()
            if locked is None or locked.state != State.SEALING:
                return False
            locked.sealed_input = sealed
            locked.state = State.REQUESTED
            locked.save(update_fields=["sealed_input", "state"])
    except IntegrityError:  # another server task started meanwhile
        _end_sealing(
            task_id,
            "Not run: another server task started first. Ask again once it has finished.",
        )
        return False
    return True


def lapse_sealing(now=None) -> int:
    """Tasks the worker did not hand over in SEALING_MINUTES (it was stopped)."""
    now = now or timezone.now()
    return HostTask.objects.filter(
        state=State.SEALING,
        requested_at__lt=now - datetime.timedelta(minutes=SEALING_MINUTES),
    ).update(
        state=State.FAILED,
        finished_at=now,
        sealed_input="",
        summary="Not run: the background worker did not hand the token to the server in time. "
        "Check System administration and ask again.",
    )


def check_restore(request, backup: str, confirmation: str) -> None:
    """A restore needs a fresh passkey or authenticator check in this
    session, the word RESTORE typed exactly, and a backup point the server
    listed that this release can take (D98). The agent checks the point again
    against the backups that really exist."""
    from core import backup_points, demo_mode, fresh_mfa, preview

    demo_mode.refuse_switched(request, error=HostTaskRefused)
    if request is not None and preview.current_for(request.user) is not None:
        raise HostTaskRefused("Leave the homeowner view first.")
    if request is None or not fresh_mfa.is_fresh(request):
        raise HostTaskRefused(fresh_mfa.refusal(request))
    if confirmation != RESTORE_WORD:
        raise HostTaskRefused(f"Type {RESTORE_WORD} in capitals to confirm the restore.")
    point = backup_points.find(backup)
    if point is None:
        raise HostTaskRefused("Choose one of the backup points listed on this page.")
    if point.refusal:
        raise HostTaskRefused(f"That backup cannot be restored here. {point.refusal}")


def last_test_alert() -> HostTask | None:
    return HostTask.objects.filter(kind=Kind.TEST_ALERT).select_related("requested_by").first()


def last_restart() -> HostTask | None:
    """The newest one asked for that isn't waiting for its window or was canceled there."""
    return (
        HostTask.objects.filter(kind=Kind.RESTART_APP)
        .exclude(state=State.SCHEDULED)
        .exclude(state=State.REFUSED, run_after__isnull=False)
        .select_related("requested_by")
        .first()
    )


def scheduled_restart() -> HostTask | None:
    """The restart of the portal set for the restart window."""
    return (
        HostTask.objects.filter(kind=Kind.RESTART_APP, state=State.SCHEDULED)
        .select_related("requested_by")
        .first()
    )


def window_start(kind: str) -> datetime.datetime:
    """When a restart set for the window starts, with the window held until the task is
    written: one restart of a kind waits, and none keeps the start of a window just moved."""
    from core import restart_window

    restart_window.locked()
    if HostTask.objects.filter(kind=kind, state=State.SCHEDULED).exists():
        raise HostTaskRefused("A restart is already set for the restart window.")
    return restart_window.next_start()


def cancel_restart(actor, *, request=None) -> HostTask:
    """Cancel the restart of the portal that waits for the window (sysadmins)."""
    from audit.services import record_event
    from core import demo_mode

    demo_mode.refuse_switched(request, error=HostTaskRefused)
    policy.require(actor, "system.run_task")
    with transaction.atomic():
        task = (
            HostTask.objects.select_for_update()
            .filter(kind=Kind.RESTART_APP, state=State.SCHEDULED)
            .first()
        )
        if task is None:
            raise HostTaskRefused("No restart is set for the restart window.")
        task.state, task.summary = State.REFUSED, "Canceled."
        task.finished_at = task.notified_at = timezone.now()
        task.save(update_fields=["state", "summary", "finished_at", "notified_at"])
        record_event(
            "system.task_decided",
            actor=actor,
            request=request,
            target=task,
            metadata={"kind": task.kind, "decision": "cancel"},
        )
    return task


def restart_wait(now=None) -> datetime.timedelta | None:
    """How long until another restart may be asked for (None: now)."""
    last = last_restart()
    if last is None:
        return None
    left = last.requested_at + RESTART_COOLDOWN - (now or timezone.now())
    return left if left > datetime.timedelta(0) else None


def check_restart(confirmation: str) -> None:
    """A restart needs its confirmation page's fixed value and no other
    restart asked for in the last RESTART_COOLDOWN (D91)."""
    if confirmation != RESTART_CONFIRM_VALUE:
        raise HostTaskRefused("Confirm the restart on its own page first.")
    left = restart_wait()
    if left is not None:
        minutes = max(1, -(-int(left.total_seconds()) // 60))
        raise HostTaskRefused(
            "The portal was restarted a few minutes ago. Another restart can be asked for in "
            f"{minutes} minute{'s' if minutes != 1 else ''}."
        )


_CONTROL = re.compile(r"[^\t\n\x20-\x7e]")


def clean(text: str, limit: int) -> str:
    """Agent text for display: printable characters only, capped. The agent
    already strips it; this is the second guard (it writes straight to SQL)."""
    return _CONTROL.sub("", text or "")[:limit]


def record_finished() -> int:
    """Audit each finished task once (``system.task_finished``: kind, state).
    Run by the agent through ``manage.py record_host_tasks``. Returns how many."""
    from audit.models import Channel
    from audit.services import record_event

    done = 0
    pending = HostTask.objects.filter(finished_at__isnull=False, audited_at__isnull=True)
    for task in pending.order_by("id"):
        with transaction.atomic():
            locked = (
                HostTask.objects.select_for_update(skip_locked=True)
                .filter(pk=task.pk, audited_at__isnull=True)
                .first()
            )
            if locked is None:
                continue
            kind = locked.kind if locked.kind in BY_KIND else "unknown"
            metadata = {"kind": kind, "state": locked.state}
            if kind == Kind.RESEED_DEMO and locked.dataset:
                metadata["dataset"] = locked.dataset
            if kind == Kind.RESTORE_BACKUP and locked.backup:
                metadata["backup"] = locked.backup
            if kind == Kind.INSTALL_PREVIEW and locked.preview_tag:
                metadata["preview_tag"] = locked.preview_tag
                metadata["preview_commit"] = locked.preview_commit
            # Who asked, by login id only: after a restore that login may not
            # exist in the restored data (BUG-003, 0.45.0).
            if locked.requested_by_id is None and locked.requested_by_user_id is not None:
                metadata["requested_by_user_id"] = locked.requested_by_user_id
            record_event(
                "system.task_finished",
                actor=None,
                channel=Channel.CLI,
                target=locked,
                metadata=metadata,
            )
            locked.audited_at = timezone.now()
            locked.save(update_fields=["audited_at"])
            done += 1
            if kind == Kind.MAKE_PRODUCTION and locked.state == State.SUCCEEDED:
                from core import make_production

                make_production.after_switch(locked)
    notify_finished()
    return done


# How long a result no message carried is tried again (core.tasks.host_task_results).
RESULT_MAIL_TRIES = datetime.timedelta(days=1)


def notify_finished() -> int:
    """Email each finished task's result once, and an Install update's (D98).
    A mail failure is logged and never stops the audit or the next task; when
    no message went at all (the mail service was away) the next run tries
    again, for a day after the task finished."""
    from core import task_mail
    from core.locks import held_alone

    sent = 0
    pending = HostTask.objects.filter(finished_at__isnull=False, notified_at__isnull=True)
    for pk in list(pending.order_by("id").values_list("pk", flat=True)):
        # Marked as told only once it was: a sender that stops half way leaves the result
        # for the next run, and nobody else sends it meanwhile (#560).
        with held_alone(NOTIFY_LOCK, pk) as mine:
            task = pending.select_related("requested_by").filter(pk=pk).first() if mine else None
            if task is None:
                continue
            told = True
            try:
                sent += task_mail.task_finished(task)
            except task_mail.NotSent:
                told = task.finished_at <= timezone.now() - RESULT_MAIL_TRIES
            except Exception as exc:  # never fails the agent's run
                logger.warning("host_tasks.notify_failed", extra={"error": type(exc).__name__})
            if told:
                pending.filter(pk=pk).update(notified_at=timezone.now())
    with held_alone(NOTIFY_LOCK, 0) as mine:
        if mine:
            sent += _notify_update()
    return sent


NOTIFY_LOCK = "host_tasks.notify"


def _notify_update() -> int:
    """The result of an Install update, once."""
    from core import task_mail
    from core.models import UpdateStatus

    status = (
        UpdateStatus.objects.select_related("requested_by")
        .filter(pk=1, state__in=["succeeded", "failed"], state_changed_at__isnull=False)
        .exclude(result_notified_at__gte=F("state_changed_at"))
        .first()
    )
    if status is None:
        return 0
    sent = 0
    try:
        sent = task_mail.update_finished(status)
    except task_mail.NotSent:
        if status.state_changed_at > timezone.now() - RESULT_MAIL_TRIES:
            return 0
    except Exception as exc:
        logger.warning("host_tasks.notify_failed", extra={"error": type(exc).__name__})
    # Only for the run this email was about: a newer one has its own.
    UpdateStatus.objects.filter(pk=1, state_changed_at=status.state_changed_at).update(
        result_notified_at=timezone.now()
    )
    return sent


def last_restore() -> HostTask | None:
    return HostTask.objects.filter(kind=Kind.RESTORE_BACKUP).select_related("requested_by").first()


def backups_overview() -> dict:
    """The Backups card: last local copy, last off-site copy, lock verified
    (the heartbeats backup.sh and check_offsite_lock record), plus the health
    check's own verdict."""
    from core import health, offsite
    from core.models import Heartbeat

    beats = dict(
        Heartbeat.objects.filter(name__in=["backup_local", "backup_offsite"]).values_list(
            "name", "at"
        )
    )
    try:
        ok, detail = health._backups()
    except Exception as exc:  # shown like a failed health check
        ok, detail = False, f"Check failed ({type(exc).__name__})"
    return {
        "local": beats.get("backup_local"),
        "offsite": beats.get("backup_offsite"),
        "lock": offsite.lock_proof()[0],
        "drill": health.last_drill()[0],
        "offsite_configured": offsite.configured(),
        "ok": ok,
        "detail": detail,
    }
