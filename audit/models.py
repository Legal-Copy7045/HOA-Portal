"""Append-only audit trail (CLAUDE.md "Audit", decisions D7 and D8).

``AuditEvent`` is permanent and can never change. The source IP address lives
in ``AuditEventNetwork`` so it can be purged after the retention period
without touching the event itself.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class ActorType(models.TextChoices):
    USER = "user", "User"
    ANONYMOUS = "anonymous", "Anonymous"
    SYSTEM = "system", "System"


class Channel(models.TextChoices):
    WEB = "web", "Web"
    CLI = "cli", "Management command"
    WORKER = "worker", "Background worker"


class Outcome(models.TextChoices):
    SUCCESS = "success", "Success"
    FAILURE = "failure", "Failure"
    DENIED = "denied", "Denied"


class AuditEvent(AppendOnlyModel):
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    action = models.CharField(max_length=64, db_index=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices, default=Outcome.SUCCESS)
    actor_type = models.CharField(max_length=16, choices=ActorType.choices)
    # PROTECT: users are never deleted, and audit history must keep its actor.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # True when the actor held the sysadmin role at the time (board-visible view).
    actor_is_sysadmin = models.BooleanField(default=False, db_index=True)
    channel = models.CharField(max_length=16, choices=Channel.choices, default=Channel.WEB)
    target_type = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    # Keyed hash of an identifier we must not store in clear, e.g. the email
    # typed in a failed login for an account that does not exist.
    subject_hash = models.CharField(max_length=64, blank=True)
    request_id = models.CharField(max_length=32, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-occurred_at", "-id"]
        indexes = [models.Index(fields=["target_type", "target_id"])]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(actor_type="user") | models.Q(actor__isnull=False),
                name="audit_event_user_actor_present",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.action} #{self.pk}"


class AuditEventNetwork(models.Model):
    """Source address of an audit event; deleted after AUDIT_IP_RETENTION_DAYS."""

    event = models.OneToOneField(
        AuditEvent, on_delete=models.PROTECT, primary_key=True, related_name="network"
    )
    ip_address = models.GenericIPAddressField()
    recorded_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self) -> str:
        return f"network for event #{self.event_id}"


# --- Background tasks (0.109.0, D-ACTIVITY, owner 2026-12-14) ---------------------------------
# "there needs to be a full audit log of everything the portal has done,
# including the background tasks". What each task did is in AuditEvent (its
# services record events with channel "worker"); these say that it ran, when
# and how it ended. Only the task's name is kept: never its arguments, which
# can hold ids or tokens.


class BackgroundRun(AppendOnlyModel):
    """One background job that finished: every job started from a page or
    by another job, and every failed one. Copied from the worker's own job
    table (which removes finished jobs after two weeks) by
    ``audit.background.collect``."""

    job_id = models.BigIntegerField(unique=True)
    task = models.CharField(max_length=80, db_index=True)  # short task name
    status = models.CharField(max_length=12)  # succeeded / failed / cancelled / aborted
    periodic = models.BooleanField(default=False)
    attempts = models.PositiveIntegerField(default=0)
    queued_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-finished_at", "-id"]

    def __str__(self) -> str:
        return f"background run #{self.pk}"


class BackgroundDay(AppendOnlyModel):
    """How often a scheduled task ran on one day and how many runs failed,
    written once the day is over (``audit.background.summarise``)."""

    day = models.DateField(db_index=True)
    task = models.CharField(max_length=80)
    runs = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    first_at = models.DateTimeField(null=True, blank=True)
    last_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-day", "task"]
        constraints = [
            models.UniqueConstraint(fields=["day", "task"], name="background_day_once"),
        ]

    def __str__(self) -> str:
        return f"background day #{self.pk}"
