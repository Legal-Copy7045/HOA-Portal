"""Inspections and upkeep (D-INSPECT, owner 2026-12-18): plans with a schedule
and a checklist, inspections recorded against them with photos, the problems
they find and the work orders that fix them.

Built first for the stormwater facilities (Declaration § 4.2 and Exhibit C:
inspect on or before Mar 1, Jun 1, Sep 1 and Dec 1 and after every run-off
event over one inch of rain, document every deficiency and the corrective
action, keep written records for the township), and generic for any other
common facility.

A plan is configuration (changed, never deleted; every change in its history).
An inspection is a working draft until it is filed; filing writes an
append-only ``InspectionRecord`` that never changes (corrections are
``InspectionNote`` rows). Findings move from open to fixed through a work
order or a recorded board note; each step is audited and in the history.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel

CHECKLIST_MAX = 40
ITEM_TEXT_MAX = 200
NOTE_MAX = 2000
PHOTOS_PER_INSPECTION = 40


class PlanKind(models.TextChoices):
    INSPECTION = "inspection", "Inspection (a checklist)"
    MAINTENANCE = "maintenance", "Maintenance (a task done, e.g. mowing)"


class Schedule(models.TextChoices):
    DATES = "dates", "Fixed dates every year"
    MONTHS = "months", "Every few months"
    ON_DEMAND = "on_demand", "Only when started"


class InspectionPlan(models.Model):
    """What is inspected or maintained, where, when and against which
    checklist. Retired (``active`` off), never deleted."""

    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=PlanKind.choices, default=PlanKind.INSPECTION)
    # Why: the Declaration section or resolution, shown on every record.
    citation = models.CharField(max_length=200, blank=True)
    places = models.ManyToManyField("community.CommonArea", blank=True, related_name="+")
    schedule = models.CharField(max_length=10, choices=Schedule.choices, default=Schedule.DATES)
    # Fixed dates: "MM-DD" strings, each "on or before" that day every year.
    dates = models.JSONField(default=list, blank=True)
    every_months = models.PositiveSmallIntegerField(null=True, blank=True)
    # The first due date counted (nothing before it is ever overdue).
    starts_on = models.DateField(default=timezone.localdate)
    remind_days = models.PositiveSmallIntegerField(default=14)
    # After heavy rain: rain over this many hundredths of an inch in a day
    # asks for an inspection within ``rain_days`` days. Null: no storm rule.
    rain_hundredths = models.PositiveSmallIntegerField(null=True, blank=True)
    rain_days = models.PositiveSmallIntegerField(default=2)
    # [{"key": "k1", "text": "...", "hint": "..."}]; keys never reused.
    checklist = models.JSONField(default=list, blank=True)
    # Who records: board members and the manager always; the members of this
    # facilities committee too (owner 2026-12-18), for this plan only.
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    assignee = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Where costs of the work it leads to are coded by default.
    category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # A maintenance plan done under a vendor contract (mowing, sweeping):
    # its invoices count in the plan's costs.
    contract = models.ForeignKey(
        "operations.Contract", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["title", "pk"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Inspection plans are retired, not deleted.")


class Reason(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    STORM = "storm", "After heavy rain"
    EXTRA = "extra", "Extra"


class InspectionState(models.TextChoices):
    DRAFT = "draft", "In progress"
    FILED = "filed", "Filed"
    DISCARDED = "discarded", "Discarded"


class Rating(models.TextChoices):
    GOOD = "good", "Good"
    FAIR = "fair", "Fair"
    POOR = "poor", "Poor"


class Result(models.TextChoices):
    OK = "ok", "OK"
    PROBLEM = "problem", "Problem"
    NA = "na", "N/A"


class Inspection(models.Model):
    """One inspection (or maintenance visit) against a plan. Editable only
    while a draft; filing freezes it into an ``InspectionRecord``."""

    plan = models.ForeignKey(InspectionPlan, on_delete=models.PROTECT, related_name="inspections")
    reason = models.CharField(max_length=10, choices=Reason.choices, default=Reason.SCHEDULED)
    # The scheduled date this inspection answers (null for an extra one).
    round_due = models.DateField(null=True, blank=True)
    # For a storm inspection: the day it rained, and how much (hundredths).
    storm_on = models.DateField(null=True, blank=True)
    rain_hundredths = models.PositiveSmallIntegerField(null=True, blank=True)
    weather = models.CharField(max_length=120, blank=True)
    # The plan's checklist and places as they were when someone began it, so a later
    # change to the plan never loses an answer (catch-up #321). Null: not begun yet
    # (opened by the rain watch), so it still follows the plan.
    checklist = models.JSONField(null=True, blank=True)
    places = models.JSONField(null=True, blank=True)
    # The ids of those places, kept with the names: two can have had one name. Null on
    # inspections begun before this was kept.
    place_ids = models.JSONField(null=True, blank=True)
    # {item key: {"result": ok|problem|na, "note": str, "urgent": bool}}
    answers = models.JSONField(default=dict, blank=True)
    rating = models.CharField(max_length=6, choices=Rating.choices, blank=True)
    summary = models.TextField(blank=True)
    state = models.CharField(
        max_length=10, choices=InspectionState.choices, default=InspectionState.DRAFT
    )
    # Null: opened by the rain watch (operations/rain_watch.py).
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    started_at = models.DateTimeField(default=timezone.now)
    filed_at = models.DateTimeField(null=True, blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [models.Index(fields=["plan", "state", "round_due"])]

    def __str__(self) -> str:
        return f"{self.plan.title} ({self.done_on.isoformat()})"

    def delete(self, *args, **kwargs):
        raise PermissionError("Inspections are discarded, not deleted.")

    @property
    def done_on(self):
        return timezone.localdate(self.filed_at or self.started_at)


class InspectionRecord(AppendOnlyModel):
    """The filed inspection as it stood when filed: never changed."""

    inspection = models.OneToOneField(Inspection, on_delete=models.PROTECT, related_name="record")
    plan_title = models.CharField(max_length=200)
    citation = models.CharField(max_length=200, blank=True)
    places = models.JSONField(default=list)
    checklist = models.JSONField(default=list)
    answers = models.JSONField(default=dict)
    rating = models.CharField(max_length=6, choices=Rating.choices)
    summary = models.TextField(blank=True)
    reason = models.CharField(max_length=10, choices=Reason.choices)
    round_due = models.DateField(null=True, blank=True)
    storm_on = models.DateField(null=True, blank=True)
    rain_hundredths = models.PositiveSmallIntegerField(null=True, blank=True)
    weather = models.CharField(max_length=120, blank=True)
    filed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    filed_at = models.DateTimeField(default=timezone.now)


class InspectionNote(AppendOnlyModel):
    """A correction or later remark on a filed inspection."""

    inspection = models.ForeignKey(Inspection, on_delete=models.PROTECT, related_name="notes")
    text = models.TextField()
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "pk"]


class InspectionPhoto(models.Model):
    """A photo taken during an inspection, for one checklist item (or the
    whole visit). The picture is re-encoded on the way in (orientation kept,
    every byte of metadata, location included, dropped) and stored as two
    private attachments (full and thumb). Removable only while a draft."""

    inspection = models.ForeignKey(Inspection, on_delete=models.PROTECT, related_name="photos")
    item_key = models.CharField(max_length=20, blank=True)
    caption = models.CharField(max_length=120, blank=True)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    removed = models.BooleanField(default=False)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["added_at", "pk"]

    def __str__(self) -> str:
        return f"Inspection photo {self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Inspection photos are removed, not deleted.")


class FindingState(models.TextChoices):
    OPEN = "open", "Open"
    WORK_ORDER = "work_order", "Work order"
    FIXED = "fixed", "Fixed"
    CLOSED = "closed", "Closed without work"


class Finding(models.Model):
    """A problem an inspection found (Exhibit C: "document all deficiencies
    ... and the necessary corrective actions taken"). It ends fixed (its
    work order completed) or closed with a board note saying why."""

    inspection = models.ForeignKey(Inspection, on_delete=models.PROTECT, related_name="findings")
    item_key = models.CharField(max_length=20)
    item_text = models.CharField(max_length=ITEM_TEXT_MAX)
    note = models.TextField(blank=True)
    urgent = models.BooleanField(default=False)
    state = models.CharField(max_length=12, choices=FindingState.choices, default=FindingState.OPEN)
    work_order = models.ForeignKey(
        "operations.WorkOrder", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Declaration § 3.3 (owner 2026-12-18): when an owner's alteration or
    # obstruction caused it, the board charges the cost through the
    # violation process (notice, the owner's response, then the charge).
    violation = models.ForeignKey(
        "compliance.Violation", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    follow_up_on = models.DateField(null=True, blank=True)
    resolution = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self) -> str:
        return self.item_text

    def delete(self, *args, **kwargs):
        raise PermissionError("Findings are closed, not deleted.")

    @property
    def is_open(self) -> bool:
        return self.state in (FindingState.OPEN, FindingState.WORK_ORDER)


class RainReading(models.Model):
    """A day's rain where the rain watch measures it (hundredths of an inch),
    as last read; a day read again replaces its total (the weather service
    refines recent hours). ``station`` names the place: "40.70,-79.80" (an
    location, owner 2026-12-19) or, for readings before then, a
    weather station's letters. Weather data, nothing about anyone."""

    station = models.CharField(max_length=24)
    day = models.DateField()
    hundredths = models.PositiveIntegerField(default=0)
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-day", "station"]
        constraints = [
            models.UniqueConstraint(fields=["station", "day"], name="rain_reading_station_day")
        ]

    def __str__(self) -> str:
        return f"{self.station} {self.day.isoformat()}"


class InspectionReminderMark(models.Model):
    """A reminder for one round, on one day, already handled (catch-up #265):
    ``held`` once per board member whose copy went to their digest, ``sent``
    once per person it was mailed to, ``done`` once everyone has it. An alert
    sent as something happens (heavy rain, an urgent problem) also keeps ``due``
    from the moment it is decided, so one that fails is sent again (#321). Kept in
    the database, so a cache eviction or a worker that stops never sends or
    holds it twice. The ids only."""

    DUE = "due"
    HELD = "held"
    SENT = "sent"
    DONE = "done"

    plan = models.ForeignKey(InspectionPlan, on_delete=models.CASCADE, related_name="+")
    reason = models.CharField(max_length=20)
    due_on = models.DateField()
    sent_on = models.DateField()
    kind = models.CharField(max_length=10)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "reason", "due_on", "sent_on", "kind", "user"],
                condition=models.Q(user__isnull=False),
                name="inspection_reminder_held_once",
            ),
            models.UniqueConstraint(
                fields=["plan", "reason", "due_on", "sent_on", "kind"],
                condition=models.Q(user__isnull=True),
                name="inspection_reminder_done_once",
            ),
        ]

    def __str__(self) -> str:
        return f"inspection reminder #{self.pk}"
