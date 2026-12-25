"""Covenant violations: report, notice, owner response, hearing, outcome.

No fines are assessed here (decision: tracking only until PA law is reviewed).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class ViolationCategory(models.TextChoices):
    LANDSCAPING = "landscaping", "Lawn and landscaping"
    TRASH = "trash", "Trash and recycling"
    PARKING = "parking", "Parking and vehicles"
    STRUCTURE = "structure", "Structures and exterior"
    UNAPPROVED = "unapproved", "Unapproved architectural change"
    PETS = "pets", "Pets"
    NUISANCE = "nuisance", "Noise or nuisance"
    # D-INSPECT: altering or blocking the stormwater facilities (Declaration
    # § 3.3: the owner pays what it costs to put right).
    STORMWATER = "stormwater", "Stormwater facilities"
    OTHER = "other", "Other"


class ViolationState(models.TextChoices):
    OPEN = "open", "Reported"
    NOTICED = "noticed", "Notice sent"
    RESPONDED = "responded", "Owner responded"
    HEARING = "hearing", "Hearing scheduled"
    CURED = "cured", "Cured"
    UPHELD = "upheld", "Upheld"
    DISMISSED = "dismissed", "Dismissed"
    CLOSED = "closed", "Closed"


class Violation(ScopedModel):
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    category = models.CharField(max_length=16, choices=ViolationCategory.choices)
    description = models.TextField()
    observed_on = models.DateField(default=timezone.localdate)
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(
        max_length=16, choices=ViolationState.choices, default=ViolationState.OPEN
    )
    state_changed_at = models.DateTimeField(default=timezone.now)
    noticed_at = models.DateTimeField(null=True, blank=True)
    cure_by = models.DateField(null=True, blank=True)
    # The rules' own words when the notice went out (#682): a later change of the
    # rule never rewrites a notice already given. ``notice_words_kept`` False:
    # sent before they were kept.
    notice_words_kept = models.BooleanField(default=False)
    notice_citation = models.CharField(max_length=200, blank=True)
    hearing_citation = models.CharField(max_length=200, blank=True)
    # The hearing the owner was given notice of (None: only the step's note says).
    hearing_at = models.DateTimeField(null=True, blank=True)
    hearing_place = models.CharField(max_length=200, blank=True)
    follow_up_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"
    conflict_noun = "violation"  # own matters (D65)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners see a violation once notice is sent (review A7), and only
        those from their own time owning the lot, plus any still unresolved
        (the new owner inherits the condition to cure) (review A4)."""
        from core.scoping import owner_era_q

        unresolved = models.Q(
            lot_id__in=roles.account_lot_ids,
            state__in=[ViolationState.NOTICED, ViolationState.RESPONDED, ViolationState.HEARING],
        )
        # Only violations a notice was actually sent for (one dismissed
        # before notice stays internal).
        # The era is the notice's, not the report's (CodeRabbit sweep): a
        # violation reported before a sale but noticed after it is the
        # buyer's notice, never the seller's.
        # A buyer who was told of the matter while it was open is told the
        # decision too, and may open it (the owners when the board decided).
        decided = models.Q(
            state__in=[ViolationState.CURED, ViolationState.UPHELD, ViolationState.DISMISSED]
        ) & owner_era_q(roles, created_field="state_changed_at")
        return queryset.filter(noticed_at__isnull=False).filter(
            owner_era_q(roles, created_field="noticed_at") | unresolved | decided
        )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Violation #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Violations are dismissed or closed, never deleted.")


class OwnerResponse(ScopedAppendOnlyModel):
    scope_person_path = "person"

    violation = models.ForeignKey(Violation, on_delete=models.PROTECT, related_name="responses")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"response #{self.pk}"
