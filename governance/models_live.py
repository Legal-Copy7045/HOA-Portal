"""The guided meeting (0.71.0 part C, owner 2026-12-04; D-LIVE).

A board meeting run live: the chair starts it, members check in ("I'm
here") on their own device, the chair moves item by item and opens and
closes each vote, and every member votes For, Against or Abstain on their
own device until the chair closes it. A member on the call who cannot use
the portal is marked present by phone and the chair records the votes they
say aloud; they confirm or dispute them at their next sign-in.

``LiveMeeting`` is the working state (who chairs, which item, open or
executive session, ended); every change to it is audited. Check-ins, every
ballot cast or changed, and the answers to phone-recorded votes are
append-only. The final vote of each member is the agenda's own
``BoardVote`` (one per member, written when the chair closes the vote), so
minutes, resolutions and the executive numbering stay the agenda's.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class LiveMeeting(models.Model):
    """The running state of one meeting (working record; every change is
    audited by governance.live_meeting)."""

    meeting = models.OneToOneField(
        "governance.Meeting", on_delete=models.PROTECT, related_name="live"
    )
    started_at = models.DateTimeField(default=timezone.now)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    chair = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    current_item = models.ForeignKey(
        "governance.AgendaItem",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The board-only phase (executive session) of an open board meeting; an
    # executive-session meeting is executive throughout.
    executive = models.BooleanField(default=False)
    # The chair's general minutes (0.90.0, D195): owner comments,
    # announcements, anything not under one item; autosaved.
    general_notes = models.TextField(blank=True)
    # 0.90.0 review C-3: what the chair notes while the executive session is
    # on goes to the board-only part of the minutes, never the open minutes.
    private_notes = models.TextField(blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    # One agenda (R1, owner 2026-12-17): {item id: "3" or "E1"} as the
    # meeting ended, so the minutes keep an item tabled to a later meeting
    # under the number it had here.
    agenda_numbers = models.JSONField(default=dict, blank=True)
    # F (owner 2026-12-17): the private item the chair tapped in the open
    # session; the page offers to start the executive session and take it.
    offered_item = models.ForeignKey(
        "governance.AgendaItem",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    def __str__(self) -> str:
        return f"live meeting #{self.pk}"


class CheckInHow(models.TextChoices):
    DEVICE = "device", "Checked in on their own device"
    PHONE = "phone", "Present by phone"


class MeetingCheckIn(ScopedAppendOnlyModel):
    """A member's "I'm here" (on their own device, after a fresh passkey or
    authenticator check) or the chair marking them present by phone. A
    device check-in covers that member's votes in this meeting, on that
    browser session only (``token_hash``: the hash of a random token kept in
    the session), until ``expires_at`` or the meeting ends (D-LIVE)."""

    scope_person_path = "person"

    meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="check_ins"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    how = models.CharField(max_length=8, choices=CheckInHow.choices)
    token_hash = models.CharField(max_length=64, blank=True)
    # The fresh second factor used at a device check-in (passkey or app).
    fresh_method = models.CharField(max_length=16, blank=True)
    # What let the check-in through (0.106.0 review EXP-006): "fresh" (a new
    # check) or "live_session" (the session's own sign-in while the meeting
    # was live, D-LIVE-SESSION); empty for a phone check-in or a row from
    # before 0.108.0.
    basis = models.CharField(max_length=16, blank=True, default="")
    checked_in_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["checked_in_at", "pk"]

    def __str__(self) -> str:
        return f"meeting check-in #{self.pk}"


class LiveBallot(ScopedAppendOnlyModel):
    """One vote cast or changed while a vote is open: the latest per member
    counts when the chair closes it. ``how`` is "own" (the member, on their
    own device, under ``checkin``) or "recorded" (the chair, for a member
    present by phone)."""

    scope_person_path = "person"

    decision = models.ForeignKey(
        "governance.BoardDecision", on_delete=models.PROTECT, related_name="live_ballots"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    choice = models.CharField(max_length=8)
    how = models.CharField(max_length=10)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    checkin = models.ForeignKey(
        MeetingCheckIn, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cast_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["cast_at", "pk"]

    def __str__(self) -> str:
        return f"live ballot #{self.pk}"


class PhoneVoteAnswer(ScopedAppendOnlyModel):
    """The member's answer to a vote the chair recorded for them by phone:
    confirmed, or disputed with a note. A dispute never changes the result;
    it waits for the board (``PhoneVoteDisputeResolution``) and blocks the
    approval of that meeting's minutes until then."""

    scope_person_path = "person"

    vote = models.OneToOneField(
        "governance.BoardVote", on_delete=models.PROTECT, related_name="phone_answer"
    )
    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    confirmed = models.BooleanField()
    note = models.CharField(max_length=500, blank=True)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    answered_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"phone vote answer #{self.pk}"


class DisputeOutcome(models.TextChoices):
    MINUTES = "minutes", "The minutes are corrected to say what the member said"
    REVOTE = "revote", "The item goes back to the board for a new vote"


class PhoneVoteDisputeResolution(AppendOnlyModel):
    """How the board settled a disputed phone vote (another board member
    than the one disputing)."""

    answer = models.OneToOneField(
        PhoneVoteAnswer, on_delete=models.PROTECT, related_name="resolution"
    )
    outcome = models.CharField(max_length=8, choices=DisputeOutcome.choices)
    note = models.CharField(max_length=500, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    resolved_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"phone vote dispute resolution #{self.pk}"


# --- 0.90.0: the chair's live meeting, QR check-in and minutes (D195, D196) ---------------------


class LivePhase(AppendOnlyModel):
    """The chair started (``executive``) or ended the executive session at
    this time: the minutes give its times only, never its business."""

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    executive = models.BooleanField()
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["at", "pk"]

    def __str__(self) -> str:
        return f"live phase #{self.pk}"


class LiveOutcome(models.TextChoices):
    TABLED = "tabled", "Tabled"
    NO_ACTION = "no_action", "No action"
    OWNER_VOTE = "owner_vote", "Owner vote"


class LiveItemWork(models.Model):
    """The chair's working record for one agenda item at one meeting: the
    discussion notes (autosaved, into the minutes under the item), what the
    chair did with it (tabled, no action, sent to an owner vote) and, for
    an ARC request referred to the board, the ARC outcome the motion
    proposes. Every change is audited by ids only."""

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey("governance.AgendaItem", on_delete=models.PROTECT, related_name="+")
    notes = models.TextField(blank=True)
    outcome = models.CharField(max_length=12, choices=LiveOutcome.choices, blank=True)
    # The board asked to send the question to owners (a vote is open on it).
    owner_vote_asked = models.BooleanField(default=False)
    owner_vote = models.ForeignKey(
        "governance.Vote", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    record_outcome = models.CharField(max_length=32, blank=True)
    # Where a tabled item went (the next board meeting), if there was one.
    tabled_to = models.ForeignKey(
        "governance.Meeting", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meeting", "item"], name="live_item_work_once")
        ]

    def __str__(self) -> str:
        return f"live item work #{self.pk}"


class MeetingQR(models.Model):
    """The meeting's check-in code (owner 2026-12-10): a random key per
    meeting signs a code that changes every minute. Board and owners'
    meetings: always on; a committee meeting: the committee's chair turns
    it on (``enabled``, ``committee``)."""

    meeting = models.OneToOneField("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    key = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"meeting QR #{self.pk}"


class ArrivalHow(models.TextChoices):
    QR = "qr", "Checked in with the QR code"
    WALK_IN = "walk_in", "Added by the chair"


class MeetingArrival(ScopedAppendOnlyModel):
    """Who came and when: "I'm here" after scanning the meeting's code and
    signing in, or a walk-in the chair added by hand. Once per person per
    meeting. Listed as Present in the minutes of board and owners'
    meetings; counted for an owners' meeting's quorum."""

    scope_person_path = "person"

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    how = models.CharField(max_length=8, choices=ArrivalHow.choices)
    arrived_at = models.DateTimeField(default=timezone.now)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["arrived_at", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["meeting", "person"], name="meeting_arrival_once")
        ]

    def __str__(self) -> str:
        return f"meeting arrival #{self.pk}"


class MeetingArrivalReversal(AppendOnlyModel):
    """E-3 (owner 2026-12-10: QR check-ins count toward quorum): the person
    running the meeting marks a check-in "Not present" (someone checked in
    who is not there), with a reason. The arrival itself stays; quorum, the
    attendance list and the minutes leave out a reversed one. Once per
    arrival."""

    arrival = models.OneToOneField(
        MeetingArrival, on_delete=models.PROTECT, related_name="reversal"
    )
    reason = models.CharField(max_length=300)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reversed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"meeting arrival reversal #{self.pk}"


class MinutesMode(models.TextChoices):
    NOW = "now", "Approve now"
    NEXT = "next", "Approve at the next meeting"


class LiveMinutes(models.Model):
    """The minutes assembled when the chair ends the meeting, as the chair
    edits them (working record). ``text`` is the open minutes; ``private``
    the executive session's notes (board only). Once sent for approval the
    text is fixed: approvals are bound to its SHA-256."""

    meeting = models.OneToOneField("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    text = models.TextField()
    private = models.TextField(blank=True)
    mode = models.CharField(max_length=4, choices=MinutesMode.choices, blank=True)
    assembled_at = models.DateTimeField(default=timezone.now)
    edited_at = models.DateTimeField(default=timezone.now)
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Who added each correction at the end of an executive session's text, in order (a login's
    # id; null once someone else changed that one): its author reads it back (#576).
    correction_by = models.JSONField(default=list, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, blank=True)
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # 0.90.0 review C-2: the executive part of a draft filed for the next
    # meeting, as its own board-only document (an executive-session
    # document: never the auditor's or an owner's).
    private_document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"live minutes #{self.pk}"


class LiveMinutesApproval(ScopedAppendOnlyModel):
    """A board member approved these minutes, on their own device: bound to
    the text's SHA-256. Published when a majority of the serving board has
    approved the same text."""

    scope_person_path = "person"

    minutes = models.ForeignKey(LiveMinutes, on_delete=models.PROTECT, related_name="approvals")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    sha256 = models.CharField(max_length=64)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["approved_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["minutes", "person", "sha256"], name="live_minutes_approval_once"
            )
        ]

    def __str__(self) -> str:
        return f"live minutes approval #{self.pk}"


class ActionItem(models.Model):
    """A note that became a task: who does it and by when. In that
    person's My items until done, and listed in the next board packet."""

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(
        "governance.AgendaItem", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    text = models.CharField(max_length=300)
    # 0.90.0 review C-3: added during the executive session (board only).
    private = models.BooleanField(default=False)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    due_on = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["due_on", "pk"]

    def __str__(self) -> str:
        return f"action item #{self.pk}"


# --- Attendance log (owner 2026-12-16: "log ... when each person joined and when
# they left, as well as how they joined and anything else that would be good for
# analytics"; a log to go with the minutes, never shown on screen) ----------------


class AttendanceKind(models.TextChoices):
    JOINED = "joined", "Joined"
    LEFT = "left", "Left"


class AttendanceHow(models.TextChoices):
    QR = "qr", "QR code"
    HERE = "here", "I'm here on the live page"
    PHONE = "phone", "Marked present by phone"
    WALK_IN = "walk_in", "Added by the chair"
    SELF = "self", "Tapped I'm leaving"
    CHAIR = "chair", "Marked as left by the chair"
    NOT_PRESENT = "absent", "Marked not present by the chair"
    # Owner 2026-12-16: having the live meeting's page open counts as
    # present; the portal's join link logs who joins online.
    PAGE = "page", "Had the meeting page open"
    JOIN = "join", "Through the portal's join link"
    TIMEOUT = "timeout", "Closed the meeting page"


class AttendanceWhere(models.TextChoices):
    ROOM = "room", "In the room"
    ONLINE = "online", "Online"
    PHONE = "phone", "On the phone"


class AttendanceDevice(models.TextChoices):
    PHONE = "phone", "Phone or tablet"
    COMPUTER = "computer", "Computer"


class AttendanceEvent(ScopedAppendOnlyModel):
    """One line of a meeting's attendance log: someone joined or left, when,
    how, from where and on what kind of device (a category only: never an IP
    address, browser or location, CLAUDE.md privacy). ``role`` and ``homes``
    are as they were at that moment, so a later sale or term end never
    changes a past meeting's log. Someone who leaves and comes back has a
    second pair; anyone with no "left" line was there until the meeting
    ended. A board-only record, read as the PDF and spreadsheet that go with
    the minutes (governance.attendance_log)."""

    scope_person_path = "person"

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=AttendanceKind.choices)
    at = models.DateTimeField(default=timezone.now)
    how = models.CharField(max_length=8, choices=AttendanceHow.choices)
    where = models.CharField(max_length=8, choices=AttendanceWhere.choices, blank=True)
    device = models.CharField(max_length=8, choices=AttendanceDevice.choices, blank=True)
    # owner, board, manager, household, tenant, committee or guest (comma-joined).
    role = models.CharField(max_length=80, blank=True)
    # [{"lot_id", "label", "tie"}] on the day.
    homes = models.JSONField(default=list, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["at", "pk"]
        indexes = [models.Index(fields=["meeting", "person", "at"], name="attendance_event_idx")]

    def __str__(self) -> str:
        return f"attendance event #{self.pk}"


class AttendancePing(ScopedModel):
    """When someone's open meeting page last checked in (owner 2026-12-16:
    having the live page open counts as present). Not a record: one row per
    person and meeting, overwritten as the page refreshes, so that someone
    whose page has been quiet for ten minutes is logged as having left
    (governance.attendance_log.seen and close_quiet)."""

    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    meeting = models.ForeignKey("governance.Meeting", on_delete=models.CASCADE, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.CASCADE, related_name="+")
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meeting", "person"], name="attendance_ping_once")
        ]

    def __str__(self) -> str:
        return f"attendance ping #{self.pk}"


class CertifiedMinutes(AppendOnlyModel):
    """A PDF copy of approved minutes certified by the Secretary for a bank or
    anyone else outside the association (D-MINUTES-COPY). ``attendance``: the
    board on the day of the meeting as the signer confirmed it (name, office,
    present), as printed. A correction is another copy; the latest counts."""

    approval = models.ForeignKey(
        "governance.MinutesApproval", on_delete=models.PROTECT, related_name="certified"
    )
    ref = models.CharField(max_length=12, unique=True)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, db_index=True)
    attendance = models.JSONField(default=list)
    signer_name = models.CharField(max_length=200)
    signer_office = models.CharField(max_length=200)
    fresh_check = models.BooleanField(default=False)
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    signed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"certified minutes #{self.pk}"


class MinutesWithheld(AppendOnlyModel):
    """A board-only minutes document a member recused from one of that
    meeting's items never reads in the library (D65, D197; 0.118 review
    BUG-003): the draft filed for the next meeting, its executive part, and
    the executive session minutes filed on publication. Written when the
    document is filed, for each member recused then. Also the vote record of a private
    decision (#576), of no meeting when it was by written consent."""

    meeting = models.ForeignKey(
        "governance.Meeting", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["document", "member"], name="minutes_withheld_once")
        ]

    def __str__(self) -> str:
        return f"minutes withheld #{self.pk}"
