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

from core.append_only import AppendOnlyModel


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
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"live meeting #{self.pk}"


class CheckInHow(models.TextChoices):
    DEVICE = "device", "Checked in on their own device"
    PHONE = "phone", "Present by phone"


class MeetingCheckIn(AppendOnlyModel):
    """A member's "I'm here" (on their own device, after a fresh passkey or
    authenticator check) or the chair marking them present by phone. A
    device check-in covers that member's votes in this meeting, on that
    browser session only (``token_hash``: the hash of a random token kept in
    the session), until ``expires_at`` or the meeting ends (D-LIVE)."""

    meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="check_ins"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    how = models.CharField(max_length=8, choices=CheckInHow.choices)
    token_hash = models.CharField(max_length=64, blank=True)
    # The fresh second factor used at a device check-in (passkey or app).
    fresh_method = models.CharField(max_length=16, blank=True)
    checked_in_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["checked_in_at", "pk"]

    def __str__(self) -> str:
        return f"meeting check-in #{self.pk}"


class LiveBallot(AppendOnlyModel):
    """One vote cast or changed while a vote is open: the latest per member
    counts when the chair closes it. ``how`` is "own" (the member, on their
    own device, under ``checkin``) or "recorded" (the chair, for a member
    present by phone)."""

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


class PhoneVoteAnswer(AppendOnlyModel):
    """The member's answer to a vote the chair recorded for them by phone:
    confirmed, or disputed with a note. A dispute never changes the result;
    it waits for the board (``PhoneVoteDisputeResolution``) and blocks the
    approval of that meeting's minutes until then."""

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
