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
    SHIFTS = "shifts", "Shifts on a set date"
    ON_CALL = "on_call", "Help when needed"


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
    # Turns only: shifts have their own days, help when needed has no season.
    season_start = models.DateField(null=True, blank=True)
    season_end = models.DateField(null=True, blank=True)
    turn_days = models.PositiveSmallIntegerField(default=7)
    # Fair share: at most this many turns (or shifts) each until ``fair_share_until``.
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
    # Shifts: the calendar event they belong to, so each page links to the other.
    event = models.ForeignKey(
        "comms.Event", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Help when needed: after heavy rain, ask the list for this many helpers (none: never).
    rain_helpers = models.PositiveSmallIntegerField(null=True, blank=True)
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
            models.CheckConstraint(
                condition=~models.Q(kind="turns")
                | models.Q(season_start__isnull=False, season_end__isnull=False),
                name="volunteer_turns_have_a_season",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Volunteer activities are closed, not deleted.")

    @property
    def sign_up_label(self) -> str:
        """The button that opens this activity for a volunteer."""
        return {
            ActivityKind.SHIFTS: "Pick a shift",
            ActivityKind.ON_CALL: "Join the list",
        }.get(self.kind, "Pick a turn")

    @property
    def sign_up_words(self) -> str:
        """What a prepared announcement says about signing up."""
        return {
            ActivityKind.SHIFTS: "Pick a shift on the Volunteer page. You can leave it later if "
            "your plans change.",
            ActivityKind.ON_CALL: "Join the list on the Volunteer page. We ask the people on it "
            "when help is needed; you choose each time.",
        }.get(self.kind, "Pick a turn on the Volunteer page. You can back out or swap later.")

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
    """A neighbor on an activity's list. Turns and shifts: the backup list,
    asked first when a turn or a place opens late or is missed. Help when
    needed: the list of helpers itself. Leaving sets ``left_at`` (kept)."""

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


# --- Shifts on a set date (D-VOLUNTEER-KINDS, owner 2026-12-22) --------------------------------


class VolunteerShift(models.Model):
    """One shift of an activity: a day, a start and end time, and how many
    people are needed. Canceled, never deleted."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    day = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    label = models.CharField(max_length=120, blank=True)
    people_needed = models.PositiveSmallIntegerField(default=1)
    canceled_at = models.DateTimeField(null=True, blank=True)
    cancel_note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["activity", "day", "start_time", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_time__gt=models.F("start_time")),
                name="volunteer_shift_time_order",
            ),
            models.CheckConstraint(
                condition=models.Q(people_needed__gte=1), name="volunteer_shift_people_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"shift #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Shifts are canceled, not deleted.")


class VolunteerShiftPlace(ScopedModel):
    """One person on one shift. Leaving, or being taken off, sets
    ``left_at`` and who did it (the row is kept)."""

    shift = models.ForeignKey(VolunteerShift, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    joined_at = models.DateTimeField(default=timezone.now)
    # The person, or the runner who put them on.
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Too late to back out alone: they told the runners they can't make it.
    asked_off_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)
    left_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["joined_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["shift", "person"],
                condition=models.Q(left_at__isnull=True),
                name="volunteer_shift_place_once",
            )
        ]

    def __str__(self) -> str:
        return f"shift place #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Shift places are ended, not deleted.")


# --- Help when needed (D-VOLUNTEER-KINDS, owner 2026-12-22) ------------------------------------


class CallState(models.TextChoices):
    OPEN = "open", "Help wanted"
    DONE = "done", "Done"
    CANCELED = "canceled", "Canceled"


class VolunteerCall(models.Model):
    """One request for help sent to the people on an activity's list. Its
    words are shown only to that list and to the people running it."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    what = models.CharField(max_length=200)
    details = models.TextField(max_length=1000, blank=True)
    place = models.CharField(max_length=200, blank=True)
    needed_on = models.DateField()
    needed_time = models.TimeField(null=True, blank=True)
    helpers_needed = models.PositiveSmallIntegerField(default=1)
    # Set when the rain watch asked: one request per activity and rainy day.
    rain_day = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=8, choices=CallState.choices, default=CallState.OPEN)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    close_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-needed_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(helpers_needed__gte=1), name="volunteer_call_helpers_positive"
            ),
            models.UniqueConstraint(
                fields=["activity", "rain_day"], name="volunteer_call_once_per_rain"
            ),
        ]

    def __str__(self) -> str:
        return f"call for help #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Calls for help are canceled, not deleted.")


class VolunteerCallAnswer(ScopedModel):
    """One helper's current answer to one call: coming or not this time.
    Changed in place while the call is open; each answer is audited.
    ``ended_at``: a yes that ended without them saying so (taken off the list,
    or someone took their place while their login was on hold): no answer of
    theirs, so they may be asked again (#580)."""

    call = models.ForeignKey(VolunteerCall, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    coming = models.BooleanField()
    at = models.DateTimeField(default=timezone.now)
    ended_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["call", "person"], name="volunteer_call_answer_once")
        ]

    def __str__(self) -> str:
        return f"call answer #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Answers are changed, not deleted.")


# --- The work record of a shift or a call ------------------------------------------------------


class VolunteerWorkRecord(AppendOnlyModel):
    """What was done on one shift or one call: the day, the time spent, a
    note and photos (Attachments on this record). Kept as filed."""

    activity = models.ForeignKey(VolunteerActivity, on_delete=models.PROTECT, related_name="+")
    shift = models.OneToOneField(
        VolunteerShift, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    call = models.OneToOneField(
        VolunteerCall, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    done_on = models.DateField()
    minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=1000, blank=True)
    filed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-done_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(shift__isnull=False, call__isnull=True)
                | models.Q(shift__isnull=True, call__isnull=False),
                name="volunteer_work_of_one_thing",
            )
        ]

    def __str__(self) -> str:
        return f"work record #{self.pk}"


class VolunteerWorkHelper(ScopedAppendOnlyModel):
    """Someone who helped, as filed on a work record."""

    record = models.ForeignKey(VolunteerWorkRecord, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")

    scope_person_path = "person"

    class Meta:
        ordering = ["record", "id"]
        constraints = [
            models.UniqueConstraint(fields=["record", "person"], name="volunteer_work_helper_once")
        ]

    def __str__(self) -> str:
        return f"work helper #{self.pk}"
