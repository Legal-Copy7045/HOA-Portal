"""Covenant violations: report, notice, owner response, hearing, outcome.

No fines are assessed here (decision: tracking only until PA law is reviewed).
"""

import datetime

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


def before_sale(lot_id: int, at: datetime.datetime, sold: datetime.date) -> bool:
    """Whether ``at`` was still the seller's time: before the day the home was sold,
    or that day until the sale was recorded."""
    from core.policy import sale_day_split
    from core.scoping import system_access

    day = timezone.localdate(at)
    if day != sold:
        return day < sold
    with system_access("when a home was sold that day"):
        split = sale_day_split(lot_id, sold)
    return split is not None and at < split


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
    # The day its letter first went out, by email or mail: the days to fix it count from
    # then (``services.notice_went_out``). None: only recorded so far.
    sent_on = models.DateField(null=True, blank=True)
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

    @property
    def notice_on(self) -> datetime.date | None:
        """The day of the notice: when its letter went out, else when it was recorded."""
        if self.sent_on is not None or self.noticed_at is None:
            return self.sent_on
        return timezone.localdate(self.noticed_at)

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
        # An owner added to the deed while the matter was open saw it then
        # (``unresolved``): told the decision too, they may open it from then on.
        # Set aside at a sale (#706): the notice was the seller's, also when
        # the sale was recorded with an earlier date, so the home's present
        # owners see it only once they are sent one of their own (never when
        # the board withdraws it instead).
        shared, sellers = cls._decided_matters(roles)
        return (
            queryset.filter(noticed_at__isnull=False)
            .exclude(lot_id__in=roles.account_lot_ids, pk__in=cls._set_aside())
            .exclude(pk__in=sellers)
            .filter(
                owner_era_q(roles, created_field="noticed_at")
                | unresolved
                | models.Q(pk__in=shared)
                | models.Q(pk__in=cls.noticed_in_former_time(roles))
            )
        )

    @classmethod
    def _decided(cls, lots):
        """The noticed matters of these homes the board has decided, each with the
        moment of the decision that ended the open matter (never a later step)."""
        from core.models import WorkflowEvent

        decision = (
            WorkflowEvent.objects.filter(
                workflow="violation",
                object_id=Cast(models.OuterRef("pk"), models.CharField()),
                action__in=("uphold", "mark_cured", "dismiss"),
                from_state__in=(
                    ViolationState.NOTICED,
                    ViolationState.RESPONDED,
                    ViolationState.HEARING,
                ),
            )
            .order_by("-created_at", "-pk")
            .values("created_at")[:1]
        )
        return cls._base_manager.filter(
            lot_id__in=lots,
            noticed_at__isnull=False,
            state__in=(
                ViolationState.CURED,
                ViolationState.UPHELD,
                ViolationState.DISMISSED,
                ViolationState.CLOSED,
            ),
        ).annotate(decided_at=models.Subquery(decision))

    @staticmethod
    def _recorded_late():
        """A sale recorded only after the decision, with a deed from before the notice."""
        from community.models import Ownership

        return models.Exists(
            Ownership.objects.filter(
                lot_id=models.OuterRef("lot_id"),
                created_at__gt=models.OuterRef("decided_at"),
                start_date__lte=models.OuterRef("noticed_at__date"),
            )
        )

    @staticmethod
    def _only_the_sellers(lot_id: int, noticed_at, decided_at) -> bool:
        """Whether all the owners on record at the decision had sold by the notice
        (one who left later still owned the home then)."""
        from community.services import owners_all_left

        left = owners_all_left(lot_id, decided_at)
        return left is not None and left <= timezone.localdate(noticed_at)

    @classmethod
    def sellers_matters(cls, lots) -> list[int]:
        """Matters of these homes that the dates give to the buyer but that were the
        seller's: decided before anybody recorded the sale (#765)."""
        from core.scoping import system_access

        with system_access("violations: decided before the sale was recorded"):
            rows = list(
                cls._decided(lots)
                .filter(cls._recorded_late())
                .values_list("pk", "lot_id", "noticed_at", "decided_at")
            )
        return [pk for pk, *row in rows if cls._only_the_sellers(*row)]

    @classmethod
    def _decided_matters(cls, roles) -> tuple[list[int], list[int]]:
        """(shared, sellers), in one read. Shared: the board decided them while this
        person owned the home beside an owner the notice was sent to; an upheld one
        marked cured or closed after a sale stays the seller's (0.191.0 review).
        Sellers: ``sellers_matters`` of the homes they have now."""
        lots = {*roles.account_lot_ids, *(period[0] for period in roles.former_periods)}
        if not lots:
            return [], []
        from community.services import owners_all_left
        from core.scoping import owner_era_q, system_access

        in_time = models.Case(
            models.When(owner_era_q(roles, created_field="noticed_at"), then=True),
            default=False,
            output_field=models.BooleanField(),
        )
        with system_access("violations: whose the decision was"):
            rows = list(
                cls._decided(lots)
                .annotate(in_time=in_time)
                .filter(
                    models.Q(owner_era_q(roles, created_field="decided_at"), in_time=False)
                    | models.Q(cls._recorded_late(), in_time=True, lot_id__in=roles.account_lot_ids)
                )
                .values_list("pk", "lot_id", "noticed_at", "decided_at", "in_time")
            )
        shared, sellers = [], []
        for pk, lot_id, noticed_at, decided_at, in_time in rows:
            if in_time:
                if cls._only_the_sellers(lot_id, noticed_at, decided_at):
                    sellers.append(pk)
                continue
            left = owners_all_left(lot_id, noticed_at)
            if left is None or before_sale(lot_id, decided_at, left):
                shared.append(pk)
        return shared, sellers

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

    @staticmethod
    def _ends_recorded(roles) -> dict:
        """(home, start, end) of each former ownership -> when its end was first recorded."""
        from community.models import Ownership

        return {
            (lot_id, start, end): at
            for lot_id, start, end, at in Ownership.history.filter(
                person_id=roles.filer_person_id,
                lot_id__in={lot_id for lot_id, _start, _end in roles.former_periods},
                end_date__isnull=False,
            )
            .values_list("lot_id", "start_date", "end_date")
            .annotate(at=models.Min("history_date"))
        }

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
        recorded = cls._ends_recorded(roles)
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
                if (
                    start <= day < end
                    or (day == end and moment is not None and at < moment)
                    # Sent after the deed's date, before anybody recorded the sale (#746).
                    or (day >= end and at < recorded.get((lot_id, start, end), at))
                ):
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
