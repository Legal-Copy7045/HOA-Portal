"""Volunteering (D-VOLUNTEER, owner 2026-12-18): neighbors share a job.

An activity is any job a committee (or the board) asks neighbors to help
with. Its title, subtitle and "what the job is" are written by the people
who run it. Release A: activities taken in turns (lawn care first, one
person a week). Who holds a turn is a change log (took, backed out,
swapped, assigned), never edited; the turn keeps the current holder as a
pointer written in the same transaction. Work done is an append-only
record with photos (Attachments), kept as the maintenance record.

Changed only through ``operations.volunteering``.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class ActivityKind(models.TextChoices):
    TURNS = "turns", "Take turns"


class ActivityState(models.TextChoices):
    DRAFT = "draft", "Draft"
    OPEN = "open", "Open for sign-up"
    CLOSED = "closed", "Closed"


class VolunteerActivity(models.Model):
    """One volunteer activity. Never deleted: closed. Its text and rules may
    change (each change is audited); the season and turn length are fixed
    once it opens, because the turns are made then."""

    title = models.CharField(max_length=120)
    subtitle = models.CharField(max_length=200, blank=True)
    job_text = models.TextField(blank=True, max_length=3000)
    places = models.CharField(max_length=300, blank=True)
    kind = models.CharField(max_length=12, choices=ActivityKind.choices, default=ActivityKind.TURNS)
    # Run by this committee (its active members, and the board); none: the board.
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    season_start = models.DateField()
    season_end = models.DateField()
    turn_days = models.PositiveSmallIntegerField(default=7)
    # Fair share: at most this many turns each until ``fair_share_until``.
    fair_share_max = models.PositiveSmallIntegerField(null=True, blank=True)
    fair_share_until = models.DateField(null=True, blank=True)
    back_out_hours = models.PositiveSmallIntegerField(default=48)
    swap_hours = models.PositiveSmallIntegerField(default=24)
    # A turn still open this many days before it starts: the runners are told.
    open_alert_days = models.PositiveSmallIntegerField(default=4)
    # A turn not marked done this many days after it ends: the runners are told.
    late_days = models.PositiveSmallIntegerField(default=2)
    photo_required = models.BooleanField(default=True)
    # D-VOLUNTEER-NAMES: neighbors who accepted the terms see who holds each turn (first
    # name and last initial); off, they see only "Taken". The runners always see full names.
    show_names = models.BooleanField(default=True)
    # Nothing marked done for this many days in the season: the board is told.
    safety_net_days = models.PositiveSmallIntegerField(null=True, blank=True)
    state = models.CharField(
        max_length=8, choices=ActivityState.choices, default=ActivityState.DRAFT
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-season_start", "title", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(season_end__gte=models.F("season_start")),
                name="volunteer_season_order",
            ),
            models.CheckConstraint(
                condition=models.Q(turn_days__gte=1), name="volunteer_turn_days_positive"
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Volunteer activities are closed, not deleted.")

    def places_list(self) -> list[str]:
        return [p.strip() for p in self.places.split(",") if p.strip()]

    def job_points(self) -> list[str]:
        return [line.strip(" -•\t") for line in self.job_text.splitlines() if line.strip(" -•\t")]


class VolunteerTurn(ScopedModel):
    """One turn of an activity (a week, two weeks or a day). ``holder`` is
    the current volunteer, kept equal to the newest change (same
    transaction, the turn row locked). Read through the service, which
    shows neighbors a first name and initial only."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    starts_on = models.DateField()
    ends_on = models.DateField()
    holder = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "holder"

    class Meta:
        ordering = ["activity", "starts_on", "id"]
        constraints = [
            models.UniqueConstraint(fields=["activity", "starts_on"], name="volunteer_turn_once")
        ]

    def __str__(self) -> str:
        return f"turn #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Volunteer turns are kept.")


class TurnAction(models.TextChoices):
    TOOK = "took", "Took the turn"
    BACKED_OUT = "backed_out", "Backed out"
    SWAPPED = "swapped", "Swapped"
    OFFER_TAKEN = "offer_taken", "Took an offered turn"
    ASSIGNED = "assigned", "Assigned"
    CLEARED = "cleared", "Taken off"


class VolunteerTurnChange(ScopedAppendOnlyModel):
    """Who holds a turn after this change (none: open) and who held it before."""

    turn = models.ForeignKey(VolunteerTurn, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=12, choices=TurnAction.choices)
    holder = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    previous = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    note = models.CharField(max_length=200, blank=True)
    swap = models.ForeignKey(
        "operations.VolunteerSwap",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    at = models.DateTimeField(default=timezone.now)

    scope_person_path = "holder"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        if roles.person_id is None:
            return queryset.filter(pk__in=[])
        return queryset.filter(
            models.Q(holder_id=roles.person_id) | models.Q(previous_id=roles.person_id)
        )

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["turn", "at"])]

    def __str__(self) -> str:
        return f"turn change #{self.pk}"


class SwapState(models.TextChoices):
    WAITING = "waiting", "Waiting for an answer"
    ACCEPTED = "accepted", "Accepted"
    DECLINED = "declined", "Declined"
    EXPIRED = "expired", "Ended unanswered"
    WITHDRAWN = "withdrawn", "Withdrawn"


class VolunteerSwap(ScopedModel):
    """A volunteer asks to swap their turn: with a named turn (its holder
    accepts or declines) or offered to anyone (the first taker gets it).
    Nothing changes until it is accepted. Ends unanswered ``swap_hours``
    before the asker's turn starts."""

    turn = models.ForeignKey(VolunteerTurn, on_delete=models.PROTECT, related_name="+")
    asker = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    # A trade: the turn asked for and its holder when asked. None: an offer to anyone.
    target_turn = models.ForeignKey(
        VolunteerTurn, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    target_person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    note = models.CharField(max_length=200, blank=True)
    state = models.CharField(max_length=10, choices=SwapState.choices, default=SwapState.WAITING)
    created_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "asker"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        if roles.person_id is None:
            return queryset.filter(pk__in=[])
        return queryset.filter(
            models.Q(asker_id=roles.person_id) | models.Q(target_person_id=roles.person_id)
        )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["state", "ends_at"])]

    def __str__(self) -> str:
        return f"swap #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Swap requests are kept.")


class GrassHeight(models.TextChoices):
    NONE = "", "Not asked"
    UNDER_6 = "under6", "Under 6 inches"
    SIX_TO_12 = "6to12", "6 to 12 inches"
    OVER_12 = "over12", "Over 12 inches"


class VolunteerDone(ScopedAppendOnlyModel):
    """A turn marked done: when, what was covered, how it looked before, and
    the photos (Attachments on this record). Kept as filed; the activity's
    work record (for the township, Exhibit C)."""

    turn = models.ForeignKey(VolunteerTurn, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    done_on = models.DateField()
    covered = models.CharField(max_length=300, blank=True)
    height = models.CharField(max_length=8, choices=GrassHeight.choices, blank=True, default="")
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=1000, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    scope_person_path = "person"

    class Meta:
        ordering = ["-done_on", "-id"]
        constraints = [models.UniqueConstraint(fields=["turn"], name="volunteer_done_once")]

    def __str__(self) -> str:
        return f"done #{self.pk}"


class VolunteerBackup(ScopedModel):
    """A neighbor on an activity's backup list: asked first when a turn
    opens late or is missed. Leaving sets ``left_at`` (kept)."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    joined_at = models.DateTimeField(default=timezone.now)
    left_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["joined_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["activity", "person"],
                condition=models.Q(left_at__isnull=True),
                name="volunteer_backup_once",
            )
        ]

    def __str__(self) -> str:
        return f"backup #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Backup list entries are ended, not deleted.")


class VolunteerTerms(AppendOnlyModel):
    """The Volunteer Agreement, Release of Liability, Assumption of Risk and
    Indemnity, by version. The newest version is in force; every volunteer
    accepts it before their first sign-up and again after a new version."""

    version = models.PositiveSmallIntegerField(unique=True)
    title = models.CharField(max_length=200)
    summary = models.TextField(max_length=3000)
    body = models.TextField(max_length=30000)
    adopted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    adopted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-version"]

    def __str__(self) -> str:
        return f"{self.title} (version {self.version})"


class VolunteerTermsAcceptance(ScopedAppendOnlyModel):
    """One person accepted one version: checked the box, confirmed they are
    18 or older and typed their full name (their electronic signature)."""

    terms = models.ForeignKey(VolunteerTerms, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    typed_name = models.CharField(max_length=120)
    at = models.DateTimeField(default=timezone.now)

    scope_person_path = "person"

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["person", "terms"])]

    def __str__(self) -> str:
        return f"terms acceptance #{self.pk}"


class VolunteerNotice(AppendOnlyModel):
    """A reminder or alert already sent for a turn (or an activity), so the
    daily run sends each once."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    turn = models.ForeignKey(
        VolunteerTurn, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=40)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["activity", "turn", "kind"], name="volunteer_notice_once"
            ),
            models.UniqueConstraint(
                fields=["activity", "kind"],
                condition=models.Q(turn__isnull=True),
                name="volunteer_notice_once_activity",
            ),
        ]

    def __str__(self) -> str:
        return f"volunteer notice #{self.pk}"
