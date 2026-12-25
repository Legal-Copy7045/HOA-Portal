"""Covenant violations: report, notice, owner response, hearing, outcome.

No fines are assessed here (decision: tracking only until PA law is reviewed).
"""

from django.conf import settings
from django.db import models
from django.db.models.functions import Cast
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
        # Set aside at a sale (#706): the notice was the seller's, also when
        # the sale was recorded with an earlier date, so the home's present
        # owners see it only once they are sent one of their own (never when
        # the board withdraws it instead).
        return (
            queryset.filter(noticed_at__isnull=False)
            .exclude(lot_id__in=roles.account_lot_ids, pk__in=cls._set_aside())
            .filter(
                owner_era_q(roles, created_field="noticed_at")
                | unresolved
                | decided
                | models.Q(pk__in=cls.noticed_in_former_time(roles))
            )
        )

    @classmethod
    def _set_aside(cls):
        """Notices whose last such step is the sale, not a notice sent since."""
        from core.models import WorkflowEvent

        last = (
            WorkflowEvent.objects.filter(
                workflow="violation",
                object_id=Cast(models.OuterRef("pk"), models.CharField()),
                action__in=("home_sold", "send_notice"),
            )
            .order_by("-created_at", "-pk")
            .values("action")[:1]
        )
        return (
            cls._base_manager.filter(state__in=(ViolationState.OPEN, ViolationState.DISMISSED))
            .alias(last_step=models.Subquery(last))
            .filter(last_step="home_sold")
            .values("pk")
        )

    @classmethod
    def noticed_in_former_time(cls, roles) -> dict:
        """{violation id: when its notice went out to them} for notices first
        sent while this person owned the home and sent again to a later owner
        after a sale (review 12-25, #706: ``noticed_at`` is then the buyer's).
        The seller keeps theirs as history, as it stood when they left."""
        lots = {lot_id for lot_id, _start, _end in roles.former_periods}
        if not lots:
            return {}
        from core.models import WorkflowEvent

        homes = dict(
            cls._base_manager.filter(lot_id__in=lots, noticed_at__isnull=False).values_list(
                "pk", "lot_id"
            )
        )
        if not homes:
            return {}
        ends = {period[:3]: period[3:] for period in roles.former_moments}
        out = {}
        for object_id, at in WorkflowEvent.objects.filter(
            workflow="violation", action="send_notice", object_id__in=[str(pk) for pk in homes]
        ).values_list("object_id", "created_at"):
            pk, day = int(object_id), timezone.localdate(at)
            for lot_id, start, end in roles.former_periods:
                if lot_id != homes[pk]:
                    continue
                began, moment = ends.get((lot_id, start, end), (None, None))
                if day == start and began is not None and at < began:
                    continue  # their own seller's, that morning
                if start <= day < end or (day == end and moment is not None and at < moment):
                    out[pk] = max(at, out.get(pk, at))
        return out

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
