"""Shared models. Also ensures Django sends core's post_migrate signal, which
applies runtime DB grants (see core.db_roles)."""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

from core.append_only import AppendOnlyModel


class WorkflowEvent(AppendOnlyModel):
    """One step in any workflow (ARC, invoice, violation, ...). Never changed."""

    workflow = models.CharField(max_length=32)
    object_id = models.CharField(max_length=32)
    action = models.CharField(max_length=32)
    from_state = models.CharField(max_length=32)
    to_state = models.CharField(max_length=32)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["workflow", "object_id"])]

    def __str__(self) -> str:
        return f"{self.workflow}#{self.object_id} {self.action}"


class Heartbeat(models.Model):
    """Last time a named background job ran (the worker's pulse)."""

    name = models.CharField(max_length=40, primary_key=True)
    at = models.DateTimeField()

    def __str__(self) -> str:
        return self.name


class ErrorTally(models.Model):
    """Server errors per hour (counts only: no URLs, no messages, no users)."""

    hour = models.DateTimeField(primary_key=True)
    count = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.hour:%Y-%m-%d %H}:00 ({self.count})"


class ErrorSignature(models.Model):
    """One kind of server error in one hour (decision D45): which exception
    class, which route (URL name or view path, never the request path, query
    string or URL arguments), where in our code, the status and the release,
    with a count. Never an exception message, source line, variable, user or
    IP address."""

    hour = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)
    exc_type = models.CharField(max_length=120)
    route = models.CharField(max_length=200, blank=True)
    method = models.CharField(max_length=10, blank=True)
    where = models.CharField(max_length=300, blank=True)
    status = models.PositiveSmallIntegerField()
    release = models.CharField(max_length=40, blank=True)
    count = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    # Error reports (0.82.0, owner 2026-12-07): a short traceback, one
    # "file:line in function" per line, innermost last; never source lines,
    # variables or the message. Emptied after core.issue_log.RETENTION_DAYS.
    frames = models.TextField(blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["hour", "fingerprint"], name="error_signature_per_hour")
        ]
        indexes = [models.Index(fields=["last_seen"])]

    def __str__(self) -> str:
        return f"{self.hour:%Y-%m-%d %H}:00 {self.exc_type} ({self.count})"


class IssueRecord(models.Model):
    """One kind of logged problem in one hour (Error reports, 0.82.0, owner
    2026-12-07): a failed background job, a failed email or mail send, or
    another warning or error the portal's own code logged. Like
    ``ErrorSignature``: the event name, where it came from (logger or task
    name), the exception class and a short traceback (file, line and function
    only), a few safe codes, the release and a count. Never a message body,
    request, query string, cookie, header, variable, email address, IP
    address, phone number or name. Kept ``core.issue_log.RETENTION_DAYS``."""

    class Kind(models.TextChoices):
        JOB = "job", "Background job"
        MAIL = "mail", "Email and mail"
        ERROR = "error", "Logged error"
        WARNING = "warning", "Warning"

    hour = models.DateTimeField()
    fingerprint = models.CharField(max_length=64)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    level = models.CharField(max_length=10)
    source = models.CharField(max_length=120, blank=True)
    event = models.CharField(max_length=200)
    exc_type = models.CharField(max_length=120, blank=True)
    where = models.CharField(max_length=300, blank=True)
    frames = models.TextField(blank=True)
    details = models.CharField(max_length=300, blank=True)
    release = models.CharField(max_length=40, blank=True)
    count = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["hour", "fingerprint"], name="issue_record_per_hour")
        ]
        indexes = [models.Index(fields=["last_seen"])]

    def __str__(self) -> str:
        return f"{self.hour:%Y-%m-%d %H}:00 {self.kind} {self.event} ({self.count})"


class JobRun(models.Model):
    """One run of a background job (D-JOB-LOG, ``core.job_log``): when, how
    long, how it ended and what it said, cleaned before it is stored. Never
    a job's arguments, an error's message or a person. Kept 30 days, 2 for a
    job that runs many times a day and went well (monitoring history, not a
    record the rules keep)."""

    class Outcome(models.TextChoices):
        DONE = "done", "Done"
        FAILED = "failed", "Failed"
        CUT_OFF = "cut_off", "Cut off"

    task = models.CharField(max_length=80)
    job_id = models.BigIntegerField(null=True, blank=True)
    started_at = models.DateTimeField()
    seconds = models.FloatField(null=True, blank=True)  # nobody saw the end of one cut off
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    tries = models.PositiveIntegerField(default=1)
    said = models.TextField(blank=True)  # its result, one figure to a line
    # What the code logged and the class of an error: for who sees the Error reports.
    events = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at", "-id"]
        indexes = [
            models.Index(fields=["started_at"]),
            models.Index(fields=["task", "started_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.task} {self.started_at:%Y-%m-%d %H:%M} ({self.outcome})"

    @property
    def what(self) -> str:
        from core.job_health import what

        return what(self.task)

    @property
    def result(self) -> str:
        return ", ".join(self.said.splitlines())

    @property
    def took(self) -> str:
        if self.seconds is None:
            return ""
        if self.seconds < 1:
            return "under a second"
        if self.seconds < 90:
            return f"{round(self.seconds)} second{'' if round(self.seconds) == 1 else 's'}"
        minutes = round(self.seconds / 60)
        return f"{minutes} minutes" if minutes < 120 else f"{self.seconds / 3600:.1f} hours"


class WorkerLife(models.Model):
    """The background worker that runs now, one row (D-JOB-LOG): the next one
    reads here how it ended and writes that on the timeline."""

    class Reason(models.TextChoices):
        ASKED = "asked", "Asked to stop"
        HUNG = "hung", "A job hung"
        ERROR = "error", "An error"

    started_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=10, choices=Reason.choices, blank=True)
    detail = models.CharField(max_length=120, blank=True)  # the job, or the error's class
    release = models.CharField(max_length=40, blank=True)

    def __str__(self) -> str:
        return f"worker since {self.started_at:%Y-%m-%d %H:%M}"


class AlertState(models.Model):
    """Which health checks are failing and when sysadmins were last told."""

    name = models.CharField(max_length=40, primary_key=True)
    failing = models.BooleanField(default=False)
    since = models.DateTimeField(null=True, blank=True)
    last_alerted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.name


class FeatureSetting(models.Model):
    """The board's choice for one optional feature (core.features). A missing
    row means the feature's default."""

    key = models.CharField(max_length=40, primary_key=True)
    enabled = models.BooleanField()
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.key}: {'on' if self.enabled else 'off'}"


class EnvironmentAppearance(models.Model):
    """The default color scheme of one site: the live portal, the development
    site or the test box (D182).

    A copy of production's database or a backup restore must never carry
    production's choice into the test box, so a row is read only where its
    ``instance`` matches this running server (``core.env_appearance.
    fingerprint``: a keyed hash of the server's own secret and its
    environment). A row that came in with a copy belongs to another server and
    is ignored; the masker also drops the table. No personal data."""

    instance = models.CharField(max_length=16, unique=True)
    environment = models.CharField(max_length=12)
    scheme = models.CharField(max_length=20, blank=True, default="")  # "" = the site's usual
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.environment}: {self.scheme or 'default'}"


class BackupSchedule(models.Model):
    """When the portal asks for a backup and how many to keep (D118). One row
    (pk 1), changed on Server tasks -> Backup schedule by a sysadmin, audited.
    The counts are for the newest backup of each day, week and month; the
    newest backup, safety backups and anything made while a legal hold is
    active are never removed (core/backup_schedule.py)."""

    class Mode(models.TextChoices):
        DAILY = "daily", "Every day"
        OFF = "off", "Off (backups only when started by hand)"

    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.DAILY)
    run_at = models.TimeField(default=datetime.time(2, 30))
    local_daily = models.PositiveSmallIntegerField(default=7)
    local_weekly = models.PositiveSmallIntegerField(default=4)
    local_monthly = models.PositiveSmallIntegerField(default=12)
    offsite_daily = models.PositiveSmallIntegerField(default=7)
    offsite_weekly = models.PositiveSmallIntegerField(default=4)
    offsite_monthly = models.PositiveSmallIntegerField(default=12)
    # The local date a scheduled backup was last asked for, and the id of the
    # last backup task already followed by a prune request.
    last_scheduled_on = models.DateField(null=True, blank=True)
    pruned_after_task_id = models.BigIntegerField(default=0)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"backup schedule: {self.mode}"

    @classmethod
    def get(cls) -> BackupSchedule:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class JobTime(models.Model):
    """A scheduled job a sysadmin moved to another time of day (D-JOB-TIMES,
    ``core.job_times``). No row: the time it is written with. The time before counts
    until ``starts_on``, so no day has two runs or none."""

    name = models.CharField(max_length=128, unique=True)
    run_at = models.TimeField()
    before_at = models.TimeField()
    starts_on = models.DateField()
    # Times from before those two: [the day the next one started, "HH:MM"], oldest first.
    # Whether a past month's charge posted by itself is worked out from its time then.
    earlier = models.JSONField(default=list, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return f"job time: {self.name}"


class RestartWindow(models.Model):
    """The hour of the night restarts and updates wait for (D-JOB-TIMES,
    ``core.restart_window``). One row (pk 1). The server's agent reads it for the weekly
    update of the server's own software; ``zone`` is the community's, written with it."""

    start_at = models.TimeField(default=datetime.time(1, 0))
    end_at = models.TimeField(default=datetime.time(2, 0))
    # Monday is 0. The night the server's own software is updated.
    software_day = models.PositiveSmallIntegerField(default=6)
    when_needed = models.BooleanField(default=False)
    zone = models.CharField(max_length=64, blank=True, default="")
    last_auto_at = models.DateTimeField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"restart window: {self.start_at:%H:%M} to {self.end_at:%H:%M}"


class UpdateStatus(models.Model):
    """One row, kept by the VM's update agent (infra/poc/portal-agent.sh):
    which commit runs, whether GitHub has a newer one, and an install
    requested from System status. The web app only ever sets the two
    "requested" fields; the agent on the host does the work (decision D25)."""

    branch = models.CharField(max_length=100, blank=True)
    running_commit = models.CharField(max_length=40, blank=True)
    latest_commit = models.CharField(max_length=40, blank=True)
    # The release number (VERSION) on GitHub's copy of the branch (D37).
    # A database default, so the agent's INSERT works before and after this
    # column exists (an update pulls the agent before migrating).
    latest_version = models.CharField(max_length=20, blank=True, default="", db_default="")
    behind = models.PositiveIntegerField(default=0)
    changes = models.TextField(blank=True)  # commit subjects, newest first
    # The release notes between the running version and the newest (D141): a
    # list of {"version", "date", "notes"}, newest first, each the tag's
    # CHANGELOG.md section, recorded by the agent (infra/poc/release_notes.py)
    # and only read here; null until an agent that knows how has checked.
    # Nullable or db_default, like every column the agent writes tolerantly.
    release_notes = models.JSONField(null=True, blank=True)
    # The GitHub releases page the agent found in the checkout's origin.
    releases_url = models.CharField(max_length=200, blank=True, default="", db_default="")
    checked_at = models.DateTimeField(null=True, blank=True)
    # Why the agent's last check failed (0.91.2), e.g. GitHub unreachable;
    # blank once a check works. Written tolerantly by the agent, only read here.
    check_error = models.CharField(max_length=200, blank=True, default="", db_default="")
    check_requested_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(
        max_length=12, default="idle"
    )  # idle scheduled requested running succeeded failed
    state_changed_at = models.DateTimeField(null=True, blank=True)
    # "Install tonight": the agent turns a scheduled update into a request at
    # this time (D38). Nullable, so the agent's INSERT never has to name it.
    scheduled_for = models.DateTimeField(null=True, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    message = models.CharField(max_length=300, blank=True)
    agent_seen_at = models.DateTimeField(null=True, blank=True)
    # Host security services as the agent last saw them, e.g.
    # {"falco": "active", "auditd": "active", ...} (infra/poc/harden-host.sh).
    host_security = models.JSONField(default=dict, blank=True)
    # Server memory, swap and load, from the agent every minute (D39).
    # Nullable, so the agent's INSERT never has to name it.
    host_resources = models.JSONField(null=True, blank=True)
    # The backup points restore_backup can use (D98): the local ones from the
    # agent every minute, the off-site ones every 15 minutes and after each
    # task (``manage.py backup_inventory``). Nullable for the agent's INSERT.
    backup_points = models.JSONField(null=True, blank=True)
    # When the agent started the last install, and when its result was
    # emailed (D98). Nullable, written by tolerant agent statements.
    run_started_at = models.DateTimeField(null=True, blank=True)
    result_notified_at = models.DateTimeField(null=True, blank=True)
    # D136: the agent's RSA public key (PEM), published each minute, which
    # web seals a typed secret to (only root on the server holds the private
    # key), and when the health timer's watchdog last ran (the second channel
    # that repairs a stopped agent). Nullable for the agent's INSERT.
    agent_public_key = models.TextField(blank=True, default="", db_default="")
    watchdog_seen_at = models.DateTimeField(null=True, blank=True)
    # D198: the newest preview of the next release the agent found on a test
    # system ({"tag", "version", "commit", "notes", "seen_at"}; {} for none),
    # and "running_tag" when the checkout runs one. Written by the agent's
    # check, only read here. Nullable for the agent's INSERT.
    preview = models.JSONField(null=True, blank=True)
    # D-AUTOINSTALL: on a test system (DEPLOYMENT_STAGE=poc) a sysadmin may
    # have the agent install each new release tag on main by itself, as soon
    # as its check sees it (core/auto_install.py). Never on the production
    # stage: web refuses to switch it on there and the agent, reading the
    # server's .env, ignores it and switches it off. ``auto_install_commit``
    # is the release commit the last install (any, by hand or automatic) went
    # for, written by the agent, so a release that failed is never retried by
    # itself: the next release is. ``auto_requested``: the agent, not a
    # person, asked for the install in progress or last finished.
    auto_install = models.BooleanField(default=False, db_default=False)
    auto_install_commit = models.CharField(max_length=40, blank=True, default="", db_default="")
    auto_requested = models.BooleanField(default=False, db_default=False)
    # D-CODE-KEY: this server's own key for the portal's code on GitHub, written by the
    # agent's check (infra/poc/lib.sh code_source_refresh): what GitHub said, the public
    # half to add there (never the private one) and when it was last tried.
    code_key_state = models.CharField(max_length=20, blank=True, default="", db_default="")
    code_key_public = models.CharField(max_length=200, blank=True, default="", db_default="")
    code_key_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"update status ({self.state})"

    @classmethod
    def get(cls) -> UpdateStatus:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class HostTask(models.Model):
    """A server task requested on Admin -> Server tasks (decision D36): a
    backup, a restore drill, a lock check... The web app only inserts the
    request; the VM agent (infra/poc/portal-agent.sh) claims it, runs the
    fixed command for its kind and writes back the state and a short summary.
    Rows are kept as the history; at most one is requested or running."""

    class Kind(models.TextChoices):
        BACKUP = "backup", "Take a backup"
        RESTORE_DRILL = "restore_drill", "Restore drill"
        RESTORE_DRILL_OFFSITE = "restore_drill_offsite", "Restore drill from the off-site copy"
        OFFSITE_LOCK_CHECK = "offsite_lock_check", "Check the off-site lock"
        HARDEN_HOST = "harden_host", "Re-apply host security"
        HEALTH_CHECK = "health_check", "Run the health checks"
        RESEED_DEMO = "reseed_demo", "Reseed with demo data"
        # System status -> Restart the portal (D91): web and worker, both compose files.
        RESTART_APP = "restart_app", "Restart the portal"
        # Backups -> Restore from a backup (D98): replaces the live database and
        # files with one backup point, after a safety backup.
        RESTORE_BACKUP = "restore_backup", "Restore from a backup"
        # Backup retention (D118): run after each backup; the agent asks the
        # portal which backups the schedule's counts no longer keep.
        PRUNE_BACKUPS = "prune_backups", "Remove old backups"
        # Server set-up from the browser (D136). The value of a server secret
        # is made and written on the server by the agent, never here.
        ROTATE_SECRET_KEY = "rotate_secret_key", "Rotate the Django secret key"
        ROTATE_DB_PASSWORD = "rotate_db_password", "Rotate the database passwords"
        ROTATE_KEK = "rotate_kek", "Rotate the key-encryption key"
        REPLACE_TUNNEL_TOKEN = "replace_tunnel_token", "Replace the Cloudflare tunnel token"
        RESTORE_SECRET_KEY = "restore_secret_key", "Bring back an earlier secret key"
        TUNNEL_ORPHANS = "tunnel_orphans", "Disconnect an extra tunnel container"
        FILES_TO_R2 = "files_to_r2", "Move files to Cloudflare R2"
        FILES_TO_LOCAL = "files_to_local", "Move files back to the server"
        FILES_REMOVE_LOCAL = "files_remove_local", "Remove the local copies of files"
        REPAIR_AGENT = "repair_agent", "Repair the update agent"
        REPAIR_HEALTH_TIMER = "repair_health_timer", "Repair the health check timer"
        RECOVERY_KIT = "recovery_kit", "Make a recovery kit"
        RESTORE_KIT = "restore_kit", "Restore from a recovery kit"
        # Ubuntu Pro / Livepatch with the token on Keys and connections, and a
        # clean restart of the server after kernel updates (D136).
        LIVEPATCH_ON = "livepatch_on", "Turn on Livepatch"
        LIVEPATCH_OFF = "livepatch_off", "Detach Ubuntu Pro"
        REBOOT_SERVER = "reboot_server", "Restart the server"
        # System status -> Send a test alert: the host alert path end to end.
        TEST_ALERT = "test_alert", "Send a test alert"
        # D137: the quarterly disaster recovery test (or on demand): the newest
        # off-site backup restored with the read-only key into a throwaway copy.
        DR_TEST = "dr_test", "Disaster recovery test"
        # The test box (D132): production sends a masked copy (after a second
        # board member approved it); the test box loads the newest one.
        SEND_TEST_COPY = "send_test_copy", "Send a masked copy to test"
        REFRESH_TEST_COPY = "refresh_test_copy", "Refresh from production copy"
        # 0.80.0: read-only, the latest update run from the agent's update log,
        # cleaned on the server (infra/poc/update_log.py) before it is stored.
        UPDATE_LOG = "update_log", "Show the last update log"
        # D178 (owner 2026-12-08): the one-way switch of a server installed as
        # the POC to the production stage (infra/poc/make-production.sh).
        MAKE_PRODUCTION = "make_production", "Make this the production site"
        # 0.88.0: what earlier updates left behind in Docker (older portal
        # images beyond the one kept for going back, build cache beyond 2 GB),
        # infra/poc/free-disk.sh; also run after every update.
        FREE_DISK = "free_disk", "Free disk space"
        # 0.88.0: after a migration that changed an append-only table's sealed
        # columns (core.chain_restarts.KNOWN), a new record chain run.
        RESTART_RECORD_CHAIN = "restart_record_chain", "Start a new records integrity run"
        # D198 (0.90.0): try the next release's combined code on a test system
        # (never DEPLOYMENT_STAGE=production): the preview/<version>-<n> tag
        # the agent recorded, installed by the agent from a fixed command.
        INSTALL_PREVIEW = "install_preview", "Use a preview of the next release"

    class State(models.TextChoices):
        # D136: waiting for a second board member's approval, then (a
        # replaced tunnel token only) for the sysadmin's one-time input.
        APPROVAL = "approval", "Waiting for a board member"
        # Restart the server tonight (D136): the agent requests it when due.
        SCHEDULED = "scheduled", "Scheduled"
        INPUT = "input", "Approved: waiting for the sysadmin"
        # D-KEYS (2026-12-02): the background worker seals the saved Ubuntu
        # Pro token for the agent, then the task is requested.
        SEALING = "sealing", "Being handed to the server"
        REQUESTED = "requested", "Waiting for the server"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Done"
        FAILED = "failed", "Failed"
        REFUSED = "refused", "Refused"

    ACTIVE = (State.REQUESTED, State.RUNNING)

    kind = models.CharField(max_length=30, choices=Kind.choices)
    # reseed_demo only: the dataset (community/demo), checked against the
    # registry by the portal and again by the agent; [a-z_] only (D53). The
    # agent may read this before the migration lands, hence the db_default.
    dataset = models.CharField(max_length=40, blank=True, default="", db_default="")
    # reseed_demo only: afterwards give the requester a board seat and a demo
    # home in the new data (demo_attach_requester, POC only).
    attach_requester = models.BooleanField(default=False, db_default=False)
    # restore_backup only: the backup point, "local:<stamp>" or
    # "offsite:<stamp>" (backup.sh's YYYY-MM-DDTHHMMZ). Never a path: the
    # agent checks it against the backups that really exist (D98).
    backup = models.CharField(max_length=40, blank=True, default="", db_default="")
    # Nullable since D98: a restore's own row is written back into the
    # restored database, where its requester's login may not exist.
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # The requester's login id as a plain number, kept even where that login
    # does not exist (a restore's row written back into older data: review
    # BUG-003, 0.45.0), so the history and audit still say who asked.
    requested_by_user_id = models.BigIntegerField(null=True, blank=True)
    requested_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=State.choices, default=State.REQUESTED)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Written by the agent: printable ASCII only, capped (infra/poc/host-tasks.sh).
    summary = models.CharField(max_length=500, blank=True)
    output_tail = models.TextField(blank=True)  # at most 40 lines of 200 characters
    # Set by `manage.py record_host_tasks` once the result is in the audit log.
    audited_at = models.DateTimeField(null=True, blank=True)
    # Set once the requester and the sysadmins were emailed the result (D98).
    notified_at = models.DateTimeField(null=True, blank=True)
    # D136. A secret typed in the browser for the agent (a tunnel token, an
    # earlier secret key, a recovery kit's passphrase): RSA-OAEP sealed in
    # web to the agent's own public key (only root on the server opens it),
    # cleared by the agent before it opens it. Never plaintext.
    sealed_input = models.TextField(blank=True, default="", db_default="")
    # D136. Ciphertext only: a recovery kit the agent made (served once, then
    # cleared) or the one uploaded to restore from.
    payload = models.TextField(blank=True, default="", db_default="")
    # restart_record_chain only (0.88.0): why, as the sysadmin typed it; shown
    # on the request and emailed to the board, never sent to the server.
    reason = models.CharField(max_length=300, blank=True, default="", db_default="")
    # Progress a long task reports while it runs (R2 move: counts only).
    progress = models.CharField(max_length=200, blank=True, default="", db_default="")
    # install_preview only (D198): the preview tag and commit the agent had
    # recorded when the sysadmin asked, copied from UpdateStatus.preview,
    # never typed. The agent checks the tag again (shape, on GitHub, on an
    # integration branch) before it installs anything.
    preview_tag = models.CharField(max_length=40, blank=True, default="", db_default="")
    preview_commit = models.CharField(max_length=40, blank=True, default="", db_default="")
    approved_at = models.DateTimeField(null=True, blank=True)
    # A scheduled task (Restart the server tonight): when the agent may start it.
    run_after = models.DateTimeField(null=True, blank=True)
    # A recovery kit: when it was downloaded (once).
    downloaded_at = models.DateTimeField(null=True, blank=True)
    # The requester is a party: they never approve their own request (D65, D136).
    conflict_user_fields = ("requested_by",)

    class Meta:
        ordering = ["-requested_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(state__in=["requested", "running"]),
                name="core_hosttask_one_active",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    state__in=[
                        "approval",
                        "scheduled",
                        "input",
                        "sealing",
                        "requested",
                        "running",
                        "succeeded",
                        "failed",
                        "refused",
                    ]
                ),
                name="core_hosttask_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(dataset__regex=r"^[a-z_]{0,40}$"),
                name="core_hosttask_dataset_plain",
            ),
            models.CheckConstraint(
                condition=models.Q(attach_requester=False) | models.Q(kind="reseed_demo"),
                name="core_hosttask_attach_only_reseed",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    backup__regex=r"^((local|offsite):[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z)?$"
                ),
                name="core_hosttask_backup_plain",
            ),
            models.CheckConstraint(
                condition=models.Q(backup="") | models.Q(kind="restore_backup"),
                name="core_hosttask_backup_only_restore",
            ),
        ]

    def __str__(self) -> str:
        return f"server task #{self.pk} ({self.kind}, {self.state})"

    def delete(self, *args, **kwargs):
        raise PermissionError("Server task history is kept.")


class DemoSeed(models.Model):
    """Which demo dataset was loaded, and when (``seed_demo``, decision D53).
    Shown on Settings -> Demo data. A reseed replaces the whole database, so
    the newest row is the data the portal holds now."""

    dataset = models.CharField(max_length=40)
    seeded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-seeded_at", "-id"]

    def __str__(self) -> str:
        return f"demo seed #{self.pk} ({self.dataset})"

    def delete(self, *args, **kwargs):
        raise PermissionError("Demo seed records are kept.")


class DemoPersona(models.Model):
    """A login the demo seed created for a test persona (D97). Demo mode
    (core/demo_mode.py) switches only to these: never by email or name alone.
    Written only by the seed (``core.demo_mode.mark_persona``); a reseed
    replaces the whole database, so the table holds only the dataset's own."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="demo_persona"
    )
    key = models.CharField(max_length=40, unique=True)
    label = models.CharField(max_length=160)
    position = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return f"demo persona {self.key}"


# --- Monitoring (D74) ------------------------------------------------------------------


class OpsEventKind(models.TextChoices):
    """The incident timeline's filters (core/ops_timeline.py)."""

    HEALTH = "health", "Health checks"
    ALERTS = "alerts", "Alert emails"
    BACKUPS = "backups", "Backups and drills"
    UPDATES = "updates", "Updates"
    HOST = "host", "Host security"
    PAYMENTS = "payments", "Payments"
    EMAIL = "email", "Email delivery"
    SCANS = "scans", "Malware scans"
    JOBS = "jobs", "Background jobs"
    STORAGE = "storage", "Storage"


class OpsEvent(AppendOnlyModel):
    """One line of the operational incident timeline (D74): a health check
    that started failing or recovered, an alert email, a backup or drill, an
    update installed by the VM agent, a host-security alert, a burst of
    bounced email. Operations words and counts only: never a name, an email
    address, a home, a URL or an exception message. The VM agent inserts
    update results directly (infra/poc/portal-agent.sh), hence the database
    defaults."""

    at = models.DateTimeField(default=timezone.now, db_default=Now())
    kind = models.CharField(max_length=10, choices=OpsEventKind.choices)
    # The health check's key, or what happened ("local", "restore_drill"...).
    key = models.CharField(max_length=40, blank=True, default="", db_default="")
    # problem / recovered / info
    state = models.CharField(max_length=10, default="info", db_default="info")
    message = models.CharField(max_length=300)
    count = models.PositiveIntegerField(default=0, db_default=0)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["kind", "at"]), models.Index(fields=["at"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.state} {self.key}"


class OpsTally(models.Model):
    """A count per hour of something that is not an error page but should be
    noticed when it keeps happening (D74): e.g. Stripe not answering. Counts
    only."""

    name = models.CharField(max_length=40)
    hour = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    last_code = models.CharField(max_length=40, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["name", "hour"], name="ops_tally_per_hour")]

    def __str__(self) -> str:
        return f"{self.name} {self.hour:%Y-%m-%d %H}:00 ({self.count})"


class ServerSample(models.Model):
    """The server's memory once an hour (D-SYSADMIN, owner 2026-12-18), from
    the VM agent's last report (D39), for the memory graph on System
    administration. Sizes and load only; kept 30 days (core.ops_trends)."""

    hour = models.DateTimeField(unique=True)
    mem_total_mb = models.PositiveIntegerField()
    mem_used_mb = models.PositiveIntegerField()
    swap_used_mb = models.PositiveIntegerField(default=0)
    load1 = models.FloatField(default=0)

    class Meta:
        ordering = ["-hour"]

    def __str__(self) -> str:
        return f"server {self.hour:%Y-%m-%d %H}:00"


class ProviderCheck(models.Model):
    """One automated provider test result (D107, core/provider_checks.py):
    which provider, passed or not, a short code and plain words. Never a
    key, token, address, host reply or person. Kept 90 days (monitoring
    history, not a record the rules keep)."""

    provider = models.CharField(max_length=20)
    at = models.DateTimeField(default=timezone.now)
    ok = models.BooleanField()
    code = models.CharField(max_length=40, blank=True)
    words = models.CharField(max_length=200)
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["provider", "at"]), models.Index(fields=["at"])]

    def __str__(self) -> str:
        return f"provider check {self.provider} {'ok' if self.ok else self.code}"


class GrowthSnapshot(AppendOnlyModel):
    """Once a day (D74): how big the database is, its largest tables, the
    connections in use, the uploaded files' total size and the server's
    disk. Sizes in bytes; table names only."""

    taken_on = models.DateField(unique=True)
    taken_at = models.DateTimeField(default=timezone.now)
    database_bytes = models.BigIntegerField()
    # [[table name, bytes], ...] the ten largest, largest first.
    largest_tables = models.JSONField(default=list)
    connections = models.PositiveIntegerField()
    max_connections = models.PositiveIntegerField()
    files_bytes = models.BigIntegerField(null=True, blank=True)
    files_count = models.PositiveIntegerField(null=True, blank=True)
    disk_total_bytes = models.BigIntegerField(null=True, blank=True)
    disk_free_bytes = models.BigIntegerField(null=True, blank=True)
    # "agent" (the VM's disk, from the agent) or "container" (as the web
    # container sees its root file system).
    disk_source = models.CharField(max_length=10, blank=True)

    class Meta:
        ordering = ["-taken_on"]

    def __str__(self) -> str:
        return f"growth {self.taken_on}"


class CredentialChange(AppendOnlyModel):
    """One change to a third-party service's keys and settings, made on
    System status -> Keys and connections (D93). Append-only: a change is
    never edited; approvals, refusals and cancellations are
    ``CredentialDecision`` rows, and a newer change for the same service
    supersedes an older one still waiting. The values are ``CredentialValue``
    rows, each encrypted (core/credentials.py). Names and states only here:
    never a value."""

    class Kind(models.TextChoices):
        SET = "set", "Saved"
        CLEAR = "clear", "Removed (back to the server's own setting)"
        PIN_CHANGE = "pin_change", "Change of the pinned account"

    service = models.CharField(max_length=30)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.SET)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)
    # Board approvals needed before it takes effect (0: at once), how long it
    # then waits at least, and when an unapproved change lapses.
    approvals_needed = models.PositiveSmallIntegerField(default=0)
    wait_hours = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    # The provider account the key belongs to (Stripe acct_..., SimpleFIN bank login),
    # read by the test; not a secret. Pins the account (D93).
    account_ref = models.CharField(max_length=64, blank=True)
    # The test before saving: True passed, False failed (saved anyway), None not run.
    test_ok = models.BooleanField(null=True)
    test_code = models.CharField(max_length=40, blank=True)
    saved_anyway = models.BooleanField(default=False)
    # The requester is a party: they never approve their own change (D65).
    conflict_user_fields = ("requested_by",)

    class Meta:
        ordering = ["-requested_at", "-id"]
        indexes = [models.Index(fields=["service", "requested_at"])]

    def __str__(self) -> str:
        return f"credentials {self.service} {self.kind} #{self.pk}"


class CredentialValue(AppendOnlyModel):
    """One setting of a ``CredentialChange``: AES-256-GCM, sealed for the
    background worker (to the public key of the server's CREDENTIALS_KEK, or
    under it for values saved before D-KEYS; never DJANGO_SECRET_KEY), bound
    to its name and change. ``last4`` only for secrets (what the page shows);
    ``shown`` only for plain settings such as a host or a region."""

    change = models.ForeignKey(CredentialChange, on_delete=models.PROTECT, related_name="values")
    name = models.CharField(max_length=64)
    ciphertext = models.BinaryField(blank=True, default=b"")
    cleared = models.BooleanField(default=False)
    last4 = models.CharField(max_length=4, blank=True)
    shown = models.CharField(max_length=200, blank=True)
    # Which key-encryption key sealed it (a keyed fingerprint, not the key).
    key_id = models.CharField(max_length=16, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["change", "name"], name="credential_value_once")
        ]

    def __repr__(self) -> str:  # never the ciphertext
        return f"<CredentialValue {self.name} change={self.change_id}>"

    __str__ = __repr__


class CredentialDecision(AppendOnlyModel):
    """A board member's approval or refusal of a waiting change, or its
    requester's cancellation (D93)."""

    class Decision(models.TextChoices):
        APPROVE = "approve", "Approved"
        REJECT = "reject", "Refused"
        CANCEL = "cancel", "Canceled"

    change = models.ForeignKey(CredentialChange, on_delete=models.PROTECT, related_name="decisions")
    decision = models.CharField(max_length=10, choices=Decision.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["change", "by"], name="credential_decision_once")
        ]

    def __str__(self) -> str:
        return f"{self.decision} #{self.change_id}"


# --- Security level (D111) and initial setup mode (D112) --------------------------------


class SecurityLevelChange(AppendOnlyModel):
    """The security level took effect (D111): raised by one board member at
    once, or lowered after a second board member and the 7-day notice
    (``delayed`` names the delayed action that carried it). The newest row is
    the level in force; none means the default (Medium), which only a fresh
    install has: an install upgrading from before D111 records High
    (migration 0023, BUG-012)."""

    level = models.CharField(max_length=8)
    previous = models.CharField(max_length=8)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    delayed = models.ForeignKey(
        "DelayedAction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"{self.previous} -> {self.level}"


class ApprovalRuleChange(AppendOnlyModel):
    """A setting of an approval rule changed (D181, ``core.approval_rules``):
    the newest row per (key, setting) is the value in force; none means the
    security level's default. A tightening is recorded at once; a loosening
    when its notice ends (``delayed`` names that action). ``value`` and
    ``previous`` are JSON (a choice, a number, true or false, or null)."""

    key = models.CharField(max_length=60)
    setting = models.CharField(max_length=30)
    value = models.CharField(max_length=60)
    previous = models.CharField(max_length=60, blank=True)
    how = models.CharField(max_length=20)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    delayed = models.ForeignKey(
        "DelayedAction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["key", "setting"], name="core_apprule_key")]

    def __str__(self) -> str:
        return f"{self.key}.{self.setting}"


class ApprovalRuleUse(AppendOnlyModel):
    """A step completed by one person because its approval rule allows it
    (D181): the rule is set to one board member (``basis`` "rule") or its
    escalation wait passed (``basis`` "after"). Setup mode and the sole
    board member keep ``SoloApproval``."""

    key = models.CharField(max_length=60)
    basis = models.CharField(max_length=12)
    action = models.CharField(max_length=60)
    target_type = models.CharField(max_length=60)
    target_id = models.CharField(max_length=32)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["target_type", "target_id"], name="core_ruleuse_target")]

    def __str__(self) -> str:
        return f"{self.key} {self.target_type}#{self.target_id}"


class DelayedAction(AppendOnlyModel):
    """An action that takes effect after a notice period unless another board
    member cancels it (D111: "delayed with notice"). ``approvals_needed``
    (0 or 1) is a second board member who must agree before the notice period
    starts (lowering the security level). Its state is read from its
    ``DelayedActionEvent`` rows; nothing here is ever changed."""

    kind = models.CharField(max_length=40)
    target_type = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=32, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    summary = models.CharField(max_length=200)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)
    approvals_needed = models.PositiveSmallIntegerField(default=0)
    delay_hours = models.PositiveIntegerField()

    class Meta:
        ordering = ["proposed_at", "id"]
        indexes = [
            models.Index(fields=["kind", "target_type", "target_id"], name="core_delayed_target")
        ]

    def __str__(self) -> str:
        return f"{self.kind} #{self.pk}"


class BoardPermissionMatrix(AppendOnlyModel):
    """One version of the board permissions matrix (D170, owner
    2026-12-02): which board offices may take each narrowed board action.
    ``narrowed`` maps an action to the columns still ticked (president,
    vice_president, treasurer, secretary, director); an action not in it is
    every board member's. The newest row is in force; none means every box
    ticked. A version takes effect only when a second board member agrees
    to the proposal (``delayed``); going back is a new version, never an
    edit (``core.board_matrix``)."""

    narrowed = models.JSONField(default=dict, blank=True)
    previous = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    delayed = models.ForeignKey(
        DelayedAction, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"board permissions v{self.pk}"


class DelayedActionEvent(AppendOnlyModel):
    class Kind(models.TextChoices):
        APPROVED = "approved", "Agreed by a second board member"
        CANCELLED = "cancelled", "Canceled"
        APPLIED = "applied", "Took effect"
        FAILED = "failed", "Could not take effect"

    action = models.ForeignKey(DelayedAction, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    note = models.CharField(max_length=300, blank=True)
    # Initial setup mode (D112): agreed or applied at once by one person.
    alone_in_setup_mode = models.BooleanField(default=False)

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["action"],
                condition=models.Q(kind__in=["cancelled", "applied", "failed"]),
                name="delayed_action_ends_once",
            ),
            models.UniqueConstraint(
                fields=["action"],
                condition=models.Q(kind="approved"),
                name="delayed_action_agreed_once",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} #{self.action_id}"


class SetupModeEvent(AppendOnlyModel):
    """Initial setup mode (D112) started, ended or was entered again. The
    newest row is the state; none means off."""

    class Kind(models.TextChoices):
        STARTED = "started", "Started (fresh install)"
        COMPLETED = "completed", "Ended: setup complete"
        ENDED_EARLY = "ended_early", "Ended early by a board member"
        REENTERED = "reentered", "Entered again for testing"
        # D-SETUPREOPEN (0.105.0): one board member asked, another agreed.
        REOPENED = "reopened", "Reopened by two board members"
        TIME_UP = "time_up", "Ended: 72 hours after reopening"

    kind = models.CharField(max_length=12, choices=Kind.choices)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    reason = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return self.kind


class SoloApproval(AppendOnlyModel):
    """A step that needs a second person, completed by one board member in
    initial setup mode with a fresh second factor (D112): the record behind
    "approved alone in setup mode"."""

    action = models.CharField(max_length=60)
    target_type = models.CharField(max_length=60)
    target_id = models.CharField(max_length=32)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    # Why one person could complete it (D177): initial setup mode (D112) or
    # the sole board member. Area and lot number for the handover list (no
    # personal data).
    basis = models.CharField(
        max_length=16,
        choices=[("setup_mode", "Initial setup mode"), ("sole_board", "Sole board member")],
        default="setup_mode",
    )
    area = models.CharField(max_length=40, blank=True)
    lot_number = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["target_type", "target_id"], name="core_solo_target")]

    def __str__(self) -> str:
        return f"{self.action} {self.target_type}#{self.target_id}"


class SoleBoardAcknowledgement(AppendOnlyModel):
    """A board member acknowledged the steps a sole board member completed
    alone (D177), through the SoloApproval with id ``through_id``."""

    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    through_id = models.PositiveBigIntegerField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"acknowledged through #{self.through_id}"


# --- Incident response (D108) ------------------------------------------------------------


class IncidentSeverity(models.TextChoices):
    """docs/incident-response.md "Severity levels"."""

    SEV1 = "sev1", "Severity 1: critical"
    SEV2 = "sev2", "Severity 2: high"
    SEV3 = "sev3", "Severity 3: moderate"
    SEV4 = "sev4", "Severity 4: low"


class IncidentKind(models.TextChoices):
    SECURITY = "security", "Security"
    PRIVACY = "privacy", "Possible exposure of personal information"
    OPERATIONAL = "operational", "Operational (outage or failure)"


class Incident(AppendOnlyModel):
    """A declared security or operational incident (D108). Append-only: what
    happens next is ``IncidentEntry`` rows (notes, actions, severity changes)
    and one ``IncidentClosure`` with the post-incident review. Words typed
    here are operations words; the form says not to type names, addresses
    or keys."""

    declared_at = models.DateTimeField(default=timezone.now)
    declared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=IncidentKind.choices)
    severity = models.CharField(max_length=4, choices=IncidentSeverity.choices)
    summary = models.TextField(max_length=2000)

    class Meta:
        ordering = ["-declared_at", "-id"]

    def __str__(self) -> str:
        return f"incident #{self.pk}"


class IncidentEntryKind(models.TextChoices):
    NOTE = "note", "Note"
    ACTION = "action", "Action taken"
    CONTAINMENT = "containment", "Containment step"
    SEVERITY = "severity", "Severity changed"
    NOTICE = "notice", "Notice sent (owners, counsel, authorities)"


class IncidentEntry(AppendOnlyModel):
    """One line of an incident's timeline. Never changed: a correction is a
    new entry."""

    incident = models.ForeignKey(Incident, on_delete=models.PROTECT, related_name="entries")
    at = models.DateTimeField(default=timezone.now)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=12, choices=IncidentEntryKind.choices)
    text = models.TextField(max_length=2000)
    # Set on a severity change: the new severity.
    severity = models.CharField(max_length=4, choices=IncidentSeverity.choices, blank=True)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"incident entry #{self.pk}"


class BreachAssessment(models.TextChoices):
    NO_PERSONAL_DATA = "none", "No personal information was involved"
    NOT_A_BREACH = "not_breach", "Personal information involved, counsel: not a notifiable breach"
    NOTIFIED = "notified", "Notifiable breach: notices sent as counsel advised"


class IncidentClosure(AppendOnlyModel):
    """The incident closed, with its post-incident review (D108)."""

    incident = models.OneToOneField(Incident, on_delete=models.PROTECT, related_name="closure")
    closed_at = models.DateTimeField(default=timezone.now)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    breach_assessment = models.CharField(max_length=12, choices=BreachAssessment.choices)
    cause = models.TextField(max_length=2000)
    review = models.TextField(max_length=4000)
    follow_ups = models.TextField(max_length=2000, blank=True)

    def __str__(self) -> str:
        return f"incident closure #{self.pk}"


class DashboardVisit(models.Model):
    """When someone last had the dashboard open (D133): ``seen_at`` is the
    latest load and ``anchor`` the end of their previous visit (a gap of more
    than 30 minutes starts a new one), the time "Since you were last here"
    counts from. One row per login; holds times only, never content."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    seen_at = models.DateTimeField(default=timezone.now)
    anchor = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"dashboard visit #{self.pk}"


class PortalPresence(models.Model):
    """A signed-in browser's latest use (D-BUSY, ``core.busy``), for the warning
    before a restart. The latest moment only: no page, address or history.
    ``key`` is a random mark, never the session itself. Removed
    on signing out and half an hour after the last use."""

    key = models.CharField(max_length=64, primary_key=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    role = models.CharField(max_length=16)  # analytics.recorder.ROLES
    device = models.CharField(max_length=8)  # phone or desktop
    seen_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return f"{self.role} on a {self.device}"


# --- Server set-up from the browser (D136) ---------------------------------------------


class HostTaskDecision(AppendOnlyModel):
    """A board member's approval or refusal of a guarded server task, or its
    requester's cancellation (D136, like ``CredentialDecision``). Nobody
    approves their own request. ``alone``: taken without a second person
    because none could approve (setup mode, or no other board member with a
    second factor yet), recorded so the board sees it."""

    class Decision(models.TextChoices):
        APPROVE = "approve", "Approved"
        REJECT = "reject", "Refused"
        CANCEL = "cancel", "Canceled"

    task = models.ForeignKey(HostTask, on_delete=models.PROTECT, related_name="decisions")
    decision = models.CharField(max_length=10, choices=Decision.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    alone = models.BooleanField(default=False)

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["task", "by"], name="host_task_decision_once")
        ]

    def __str__(self) -> str:
        return f"{self.decision} task #{self.task_id}"


class CredentialReseal(AppendOnlyModel):
    """A ``CredentialValue`` sealed again under a new key-encryption key
    (D136, Rotate CREDENTIALS_KEK), or web's copy under CREDENTIALS_WEB_KEK
    of a value web needs (D-KEYS). The value rows stay as they were
    (append-only); readers take the copy whose ``key_id`` is a key they hold.
    Same associated data as the original, so it cannot be moved."""

    value = models.ForeignKey(CredentialValue, on_delete=models.PROTECT, related_name="reseals")
    key_id = models.CharField(max_length=16)
    ciphertext = models.BinaryField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["value", "key_id"], name="credential_reseal_once")
        ]

    def __repr__(self) -> str:  # never the ciphertext
        return f"<CredentialReseal value={self.value_id} key={self.key_id}>"

    __str__ = __repr__


class FileStoreSwitch(AppendOnlyModel):
    """Where uploaded files are read and written (D136): the newest row wins,
    none means the server's own settings (.env). Written by the "Move files"
    server tasks after every file was copied and checked; read once when web
    and worker start."""

    class Target(models.TextChoices):
        LOCAL = "local", "The server's own file store"
        R2 = "r2", "Cloudflare R2"

    target = models.CharField(max_length=10, choices=Target.choices)
    files = models.PositiveIntegerField(default=0)
    task_id = models.BigIntegerField(null=True, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"file store -> {self.target}"


class RecoveryKitDeferral(AppendOnlyModel):
    """ "I'll do this later" on the setup wizard's recovery kit step (D136):
    the wizard may finish, and System status and My items keep asking until
    a kit is downloaded."""

    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]


class DrTest(AppendOnlyModel):
    """One disaster recovery test (D137): the newest off-site backup,
    fetched with the bucket's read-only key, restored into a throwaway
    database and file area on this server and checked (migrations, row
    counts against the backup's manifest, a sample of files by SHA-256, the
    append-only protections), timed against the 2-hour target, and torn down.
    Recorded by the server agent through ``manage.py record_dr_test`` (or,
    when the agent was cut off, by ``record_host_tasks``). Operations words
    and counts only: never a name, an address, a key or a path."""

    class Outcome(models.TextChoices):
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        REFUSED = "refused", "Did not start"

    class Trigger(models.TextChoices):
        SCHEDULED = "scheduled", "Quarterly schedule"
        ON_DEMAND = "on_demand", "Started by a sysadmin"

    task = models.OneToOneField(
        HostTask, null=True, blank=True, on_delete=models.PROTECT, related_name="dr_test"
    )
    trigger = models.CharField(max_length=10, choices=Trigger.choices)
    requested_by_user_id = models.BigIntegerField(null=True, blank=True)
    recorded_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    # backup.sh's stamp of the backup restored (YYYY-MM-DDTHHMMZ), or "".
    backup_stamp = models.CharField(max_length=20, blank=True, default="")
    # From the start of the download to the restored copy checked.
    restore_seconds = models.PositiveIntegerField(null=True, blank=True)
    target_seconds = models.PositiveIntegerField(default=7200)
    # Each check by its fixed name -> {"ok": bool, "detail": short words}.
    checks = models.JSONField(default=dict, blank=True)
    failed_step = models.CharField(max_length=40, blank=True, default="")
    reason = models.CharField(max_length=300, blank=True, default="")
    # Whether the throwaway copy was removed (None: not known).
    torn_down = models.BooleanField(null=True)

    class Meta:
        ordering = ["-recorded_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    backup_stamp__regex=r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{4}Z)?$"
                ),
                name="core_drtest_stamp_plain",
            )
        ]

    @property
    def within_target(self) -> bool | None:
        if self.restore_seconds is None:
            return None
        return self.restore_seconds <= self.target_seconds

    def __str__(self) -> str:
        return f"DR test #{self.pk} ({self.outcome})"


class TestCopyState(models.Model):
    """The masked production copy (D132), one row. On production: when a copy
    was last sent, and production's copy-signing public key (shown to paste on
    the test box). On the test box: its own public key (to paste on
    production), which copy is loaded, and the heartbeat it last wrote. Public
    keys, stamps and times only: never a private key."""

    box_public_key = models.CharField(max_length=120, blank=True)
    production_public_key = models.CharField(max_length=120, blank=True)
    keys_seen_at = models.DateTimeField(null=True, blank=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    last_sent_stamp = models.CharField(max_length=20, blank=True)
    loaded_at = models.DateTimeField(null=True, blank=True)
    loaded_stamp = models.CharField(max_length=20, blank=True)
    loaded_release = models.CharField(max_length=40, blank=True)
    operator_link_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    heartbeat_version = models.CharField(max_length=40, blank=True)
    heartbeat_since = models.DateTimeField(null=True, blank=True)
    # Production: the test box's signed heartbeat as the worker last read it. The
    # web server has no key to the bucket's writer, and checks the signature here.
    box_heartbeat = models.TextField(blank=True)

    def __str__(self) -> str:
        return "test copy state"

    @classmethod
    def get(cls) -> TestCopyState:
        return cls.objects.get_or_create(pk=1)[0]


# --- Tamper-evident record chain (D-CHAIN, core/record_chain.py) ----------------------------


class ChainEpoch(AppendOnlyModel):
    """One run of the record chain. A new epoch starts when there is none (a
    new or emptied database: install, demo reseed, masked test copy) or when
    a sysadmin starts one after a restore from a backup. Every start is
    audited and emailed to the board and the sysadmins (D-CHAIN)."""

    epoch = models.CharField(max_length=32, unique=True)  # random hex, not a secret
    reason = models.CharField(max_length=24)  # a code: first / restore / restart
    started_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class ChainSeal(AppendOnlyModel):
    """One sealing step of one table's chain: the rows it covers (by key
    range, or by key list for tables whose keys are not in insertion order),
    how many, the columns hashed, and the running head hash. Hashes, counts
    and row keys only: never a value from the rows themselves."""

    MODE_SEQ = "seq"
    MODE_SET = "set"

    epoch = models.CharField(max_length=32)
    chain = models.CharField(max_length=80)  # the table's name
    seq = models.PositiveIntegerField()
    mode = models.CharField(max_length=3)
    from_pk = models.BigIntegerField(null=True, blank=True)  # seq: exclusive
    to_pk = models.BigIntegerField(null=True, blank=True)  # seq: inclusive
    pks = models.JSONField(default=list, blank=True)  # set: the keys, sorted
    row_count = models.PositiveIntegerField()
    total = models.PositiveBigIntegerField()  # rows sealed in this chain so far
    columns = models.JSONField(default=list)
    prev_head = models.CharField(max_length=64)
    head = models.CharField(max_length=64)
    sealed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["chain", "seq"]
        constraints = [
            models.UniqueConstraint(
                fields=["epoch", "chain", "seq"], name="core_chainseal_one_step"
            )
        ]


class ChainWatermark(models.Model):
    """The highest key each sequential chain saw at the last sealing run:
    the next run seals only up to it, so a row whose transaction was still
    open at the last run (its key taken, not yet committed) is never skipped
    and then mistaken for one inserted in the middle. Operational state,
    not a record: changing it only delays sealing."""

    epoch = models.CharField(max_length=32)
    chain = models.CharField(max_length=80)
    observed_max = models.BigIntegerField()
    observed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["epoch", "chain"], name="core_chainwatermark_one")
        ]

    def __str__(self) -> str:
        return f"{self.chain} up to {self.observed_max}"


class ChainAnchor(AppendOnlyModel):
    """The daily anchor: every chain's head (table, step, last key, count,
    head hash), kept here and, where the off-site bucket is configured, also
    written there under its lock. Hashes and counts only."""

    epoch = models.CharField(max_length=32)
    written_at = models.DateTimeField(default=timezone.now)
    chains = models.JSONField(default=list)
    digest = models.CharField(max_length=64)
    offsite_key = models.CharField(max_length=200, blank=True)
    offsite_state = models.CharField(max_length=60)  # written / not configured / failed (code)

    class Meta:
        ordering = ["-written_at", "-id"]


class ChainVerification(AppendOnlyModel):
    """One verification of the record chain (nightly or on demand): when,
    the result, how many chains and rows, and the problems found in
    operations words (table names, step numbers, counts; never a value)."""

    epoch = models.CharField(max_length=32, blank=True)
    ran_at = models.DateTimeField(default=timezone.now)
    ok = models.BooleanField()
    chains = models.PositiveIntegerField(default=0)
    rows = models.PositiveBigIntegerField(default=0)
    offsite = models.CharField(max_length=60)  # compared / none yet / not configured / failed
    problems = models.JSONField(default=list, blank=True)
    trigger = models.CharField(max_length=12)  # nightly / command

    class Meta:
        ordering = ["-ran_at", "-id"]


class BackgroundRun(models.Model):
    """One press of a button whose work runs on the worker (owner,
    2026-12-04: "a hung api process or large batch in the background"):
    the page shows its progress from this row (core/background.py). A
    working record, not a decision: the records the work makes (ledger,
    audit, messages) stay append-only in their own tables. ``params`` holds
    ids and plain choices only, never a secret or personal data; ``key``
    makes a double press or a reload find the same run."""

    class State(models.TextChoices):
        QUEUED = "queued", "Waiting for the worker"
        RUNNING = "running", "Running"
        DONE = "done", "Finished"
        FAILED = "failed", "Did not finish"

    kind = models.CharField(max_length=60)
    key = models.CharField(max_length=200, unique=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    params = models.JSONField(default=dict, blank=True)
    state = models.CharField(max_length=10, choices=State.choices, default=State.QUEUED)
    total = models.PositiveIntegerField(default=0)
    done = models.PositiveIntegerField(default=0)
    step = models.CharField(max_length=200, blank=True)
    message = models.CharField(max_length=300, blank=True)
    error = models.CharField(max_length=300, blank=True)
    result_url = models.CharField(max_length=300, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    job_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    started_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["state", "updated_at"])]

    def __str__(self) -> str:
        return f"background run #{self.pk} ({self.kind}, {self.state})"

    @property
    def finished(self) -> bool:
        return self.state in (self.State.DONE, self.State.FAILED)

    @property
    def percent(self) -> int:
        if not self.total:
            return 0
        return min(100, int(self.done * 100 / self.total))


class AIUsage(models.Model):
    """One call to the AI service (owner 2026-12-17, D-AI-USAGE,
    ``core/ai_usage.py``): which portal feature asked, the model, the token
    counts the provider reported and the estimated cost at the provider's
    paid prices, in millionths of a dollar. Never the text sent or returned,
    never who asked."""

    at = models.DateTimeField(default=timezone.now, db_index=True)
    feature = models.CharField(max_length=24)
    model = models.CharField(max_length=64)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_micros = models.PositiveBigIntegerField(default=0)
    ok = models.BooleanField(default=True)
    # Why a call failed, as a code (core.ai_usage.REASONS), never its text.
    reason = models.CharField(max_length=24, blank=True)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"AI use: {self.feature} ({self.input_tokens}+{self.output_tokens} tokens)"


class ServiceBill(models.Model):
    """What an outside service charged in one month, as the provider itself
    says (D-SERVICE-COSTS, ``core/service_bills.py``): the total and its parts
    in millionths of a dollar. Read again each week until the provider no
    longer changes it (``final``). A figure to look at, never a record of the
    books; no key, account number or person."""

    service = models.CharField(max_length=20)
    month = models.DateField()  # the 1st of the month
    # The billing period, when it is not the calendar month; both days are in it.
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    amount_micros = models.BigIntegerField()  # below zero when credits exceed the use
    lines = models.JSONField(default=list, blank=True)  # [[the provider's name for it, micros]]
    final = models.BooleanField(default=False)
    read_at = models.DateTimeField()

    class Meta:
        ordering = ["-month", "service"]
        constraints = [
            models.UniqueConstraint(fields=["service", "month"], name="service_bill_per_month")
        ]

    def __str__(self) -> str:
        return f"{self.service} {self.month:%Y-%m}"


class ServiceBillRead(models.Model):
    """The last time the worker read a service's bill (D-SERVICE-COSTS): when
    it tried, when it last worked and a short failure code ("" = it worked)."""

    service = models.CharField(max_length=20, unique=True)
    attempted_at = models.DateTimeField()
    ok_at = models.DateTimeField(null=True, blank=True)
    code = models.CharField(max_length=20, blank=True)

    def __str__(self) -> str:
        return f"{self.service} {self.code or 'ok'}"


class ServicePrice(models.Model):
    """A service's fixed price a person typed in (D-SERVICE-COSTS), because no
    connection gives it: a domain, the bank feed, a paid monitoring plan. It
    counts from ``first_month`` to ``last_month`` (empty: still running);
    ``removed_at`` takes a mistake off every month. Adding and ending are
    audited. Never an entry in the books."""

    class Per(models.TextChoices):
        MONTH = "month", "a month"
        YEAR = "year", "a year"

    name = models.CharField(max_length=80)
    amount_cents = models.PositiveIntegerField()
    per = models.CharField(max_length=5, choices=Per.choices, default=Per.MONTH)
    first_month = models.DateField()
    last_month = models.DateField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return f"service price {self.pk}"

    @property
    def month_micros(self) -> int:
        """One month's share, in millionths of a dollar."""
        micros = self.amount_cents * 10_000
        return micros // 12 if self.per == self.Per.YEAR else micros


class AIUsageNotice(models.Model):
    """The board was told this month's estimated AI cost reached ``percent``
    (80 or 100) of the portal's monthly AI limit: once per month and
    threshold (the unique constraint), as for email use (comms.usage)."""

    month = models.DateField()  # the 1st of the month, community time
    percent = models.PositiveSmallIntegerField()
    cost_micros = models.PositiveBigIntegerField()
    limit_cents = models.PositiveIntegerField()
    told_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["month", "percent"], name="ai_usage_notice_once")
        ]

    def __str__(self) -> str:
        return f"AI use {self.percent}% of the monthly limit"


class AIKeyPlan(AppendOnlyModel):
    """A board member's answer to "is this Gemini key on a paid Google plan?"
    (D-AI-PAID-KEY). ``fingerprint`` ties it to the key it was given for,
    never the key itself, so a new key asks again; the newest row counts."""

    fingerprint = models.CharField(max_length=64)
    paid = models.BooleanField()
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"Gemini key said to be {'paid' if self.paid else 'free'}"


class AIPlanWarning(AppendOnlyModel):
    """When the update that made the older readers ask for a paid Gemini key was installed
    (D-AI-PAID-KEY-OLDER): one row, written by its migration on a portal already in use.
    They stop ``core.ai.PAPERS_WARN_DAYS`` later unless a board member confirmed the key."""

    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"Asked about the Gemini key's plan since {self.at:%Y-%m-%d}"


class EmergencySheet(AppendOnlyModel):
    """One printed emergency access sheet (D-EMERGENCY-SHEET, owner
    2026-12-22). ``facts`` holds a salted
    fingerprint of each part as printed, never the words, so a printout that
    no longer matches the portal is noticed. The PDF is not kept."""

    printed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    printed_at = models.DateTimeField(default=timezone.now)
    release = models.CharField(max_length=20)
    salt = models.CharField(max_length=32)
    facts = models.JSONField(default=dict)

    class Meta:
        ordering = ["-id"]

    @property
    def number(self) -> str:
        """The number on the paper: the id, and a random part because a
        restored backup gives the same ids out again."""
        return f"{self.pk}-{self.salt[:4].upper()}"

    def __str__(self) -> str:
        return f"emergency sheet no. {self.number}"


class EmergencySheetEvent(AppendOnlyModel):
    """What happened to a printed sheet: someone confirmed that it is in the
    envelope, someone opened the envelope and found it still right, or the
    reminder went out (``reason``: a hash of what it said)."""

    class Kind(models.TextChoices):
        STORED = "stored", "In the envelope"
        CHECKED = "checked", "Checked, still right"
        REMINDED = "reminded", "Reminder sent"

    sheet = models.ForeignKey(EmergencySheet, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    reason = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"emergency sheet {self.sheet_id}: {self.kind}"


class EmergencySheetAnswer(models.Model):
    """One typed line of the emergency sheet: where a login is kept and who
    can open it, or who can open the envelope (owner 2026-12-24: "my
    handwriting is terrible"). Never a password. ``copies``: the words, sealed
    once for web and once for the worker (``core.emergency_answers``), by key
    id. ``revision`` changes with every edit, so a printed sheet that says
    something else is noticed without opening them. Not a record: an old place
    is worth forgetting, so an edit replaces it."""

    slot = models.CharField(max_length=40, unique=True)
    copies = models.JSONField(default=dict)
    unused = models.BooleanField(default=False)  # "we don't have one": not printed
    revision = models.CharField(max_length=32)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["slot"]

    def __str__(self) -> str:
        return f"emergency sheet line {self.slot}"


class FailedWork(models.Model):
    """Something the portal does by itself that failed, never ran or was cut
    off (owner 2026-12-25, D-FAILED-WORK, ``core/failed_work.py``): what it
    was, how often it was tried and how it ended. A working record like
    ``BackgroundRun``: names, ids and times only, never a job's arguments, an
    error's text or personal data."""

    class Source(models.TextChoices):
        JOB = "job", "A background job"
        RUN = "run", "Work started from a page"
        SERVER = "server", "A server task"
        CHECK = "check", "A health check"

    class State(models.TextChoices):
        TRYING = "trying", "The portal is trying again"
        OPEN = "open", "Needs someone"
        DONE = "done", "Recovered"
        CLOSED = "closed", "Dealt with"

    LIVE = (State.TRYING, State.OPEN)

    source = models.CharField(max_length=8, choices=Source.choices)
    # The scheduled job's name, "<job name>:<job id>" for a single one,
    # "<run id>", the server task's kind, or the health check's key.
    key = models.CharField(max_length=160)
    name = models.CharField(max_length=128)  # core.failed_work_kinds
    ref = models.BigIntegerField(null=True, blank=True)  # job, run or server task id
    state = models.CharField(max_length=8, choices=State.choices, default=State.TRYING)
    first_at = models.DateTimeField()
    last_at = models.DateTimeField()  # the newest failure counted
    count = models.PositiveIntegerField(default=1)
    tries = models.PositiveSmallIntegerField(default=0)  # by the portal itself
    next_try_at = models.DateTimeField(null=True, blank=True)
    pressed_at = models.DateTimeField(null=True, blank=True)
    told_at = models.DateTimeField(null=True, blank=True)  # the board's email
    ended_at = models.DateTimeField(null=True, blank=True)
    # again, pressed, scheduled, late, passed or closed (failed_work.HOW)
    how = models.CharField(max_length=10, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # Only this person is concerned (their own page work): not the board.
    only_for = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-last_at", "-id"]
        indexes = [models.Index(fields=["state", "last_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "key"],
                condition=models.Q(state__in=["trying", "open"]),
                name="failed_work_one_live",
            )
        ]

    def __str__(self) -> str:
        return f"failed work #{self.pk} ({self.name}, {self.state})"
