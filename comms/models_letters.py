"""Drafted paper letters waiting for the board's approval before they are
mailed (owner 2026-12-07: "Board approves the letters, then queue them for
mailing - a reminder should be sent if the board doesn't send them within 3
days of approval"). Imported into ``comms.models``; the service is
``comms.letter_approval``.

Every row is append-only (model, DB trigger, runtime-role grants): an
approval withdrawn is a new decision row, a reminder sent is a new row, and
letters prepared again are a new ``LetterApproval`` that names the one it
replaces. Board-side records only: owners reach none of them
(``scope_for_owner`` is empty).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel


class _BoardSideOnly(ScopedAppendOnlyModel):
    class Meta:
        abstract = True

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class LetterApproval(_BoardSideOnly):
    """One mailing's letters, held for the board's approval. ``source`` and
    ``source_id`` name what they were drafted for (``"special_assessment"``
    and its id); ``matter_lot_ids`` the homes whose matter it is (empty for a
    notice to the whole community), so nobody approves letters for their own
    home's matter (D65)."""

    mailing = models.OneToOneField("comms.Mailing", on_delete=models.PROTECT, related_name="+")
    source = models.CharField(max_length=30)
    source_id = models.PositiveBigIntegerField()
    matter_lot_ids = models.JSONField(default=list, blank=True)
    replaces = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    prepared_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-prepared_at", "-id"]
        indexes = [models.Index(fields=["source", "source_id"])]

    def __str__(self) -> str:
        return f"Letter approval #{self.pk}"

    def conflict_of_interest(self, user) -> bool:
        """Own matter (core.conflicts): the letters concern the approver's
        own home (a notice to only some homes)."""
        from core import conflicts

        return conflicts.party_to_lots(user, self.matter_lot_ids or [])


class LetterDecisionKind(models.TextChoices):
    APPROVE = "approve", "Approved"
    WITHDRAW = "withdraw", "Approval withdrawn"


class LetterApprovalDecision(_BoardSideOnly):
    """A board member's approval, or the withdrawal of the approvals so far
    (before the letters are sent). ``alone``: completed by one board member
    in initial setup mode (D112)."""

    approval = models.ForeignKey(LetterApproval, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=LetterDecisionKind.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["decided_at", "id"]

    def __str__(self) -> str:
        return f"Letter decision #{self.pk}"


class LetterReminder(_BoardSideOnly):
    """A reminder emailed to the board that approved letters are not sent
    yet: day 3 after the approval, then every 3 days, at most 3
    (``comms.letter_approval.MAX_REMINDERS``)."""

    decision = models.ForeignKey(LetterApprovalDecision, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveSmallIntegerField()
    recipients = models.PositiveIntegerField(default=0)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["decision", "number"]
        constraints = [
            models.UniqueConstraint(fields=["decision", "number"], name="letter_reminder_once"),
        ]

    def __str__(self) -> str:
        return f"Letter reminder #{self.pk}"
