"""Records for three meeting rules of the current 68 Pa.C.S. Chapter 53
(Act 115 of 2022; text in docs/reference/pa-68-5306.txt and pa-68-5308.txt).

- § 5308(d): a candidate's request for a pre-election "meet the candidates"
  session, and the session the board schedules for it.
- § 5308(e): a recording of a meeting of the association, kept available to
  owners for at least six months after the meeting.

All append-only: a request, a scheduled session and a recording are facts
that are never edited or removed (corrections are new rows).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class CandidateSessionRequest(AppendOnlyModel):
    """A candidate asked for the § 5308(d) session (once per candidate)."""

    election = models.ForeignKey(
        "governance.Election", on_delete=models.PROTECT, related_name="session_requests"
    )
    candidate = models.ForeignKey(
        "governance.Candidate", on_delete=models.PROTECT, related_name="+"
    )
    # The candidate, or the board member recording a written request.
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["requested_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "candidate"], name="governance_session_request_once"
            )
        ]


class CandidateSession(AppendOnlyModel):
    """The § 5308(d) session the board scheduled for an election: a special
    owners' meeting at least seven days before voting opens. If that meeting
    is cancelled the board schedules another (a new row); the latest
    scheduled one counts."""

    election = models.ForeignKey(
        "governance.Election", on_delete=models.PROTECT, related_name="candidate_sessions"
    )
    meeting = models.ForeignKey("governance.Meeting", on_delete=models.PROTECT, related_name="+")
    scheduled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    scheduled_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scheduled_at"]


class MeetingRecording(AppendOnlyModel):
    """A § 5308(e) recording of a meeting of the association: a link to the
    audio or video, recorded only after the presiding officer announced it at
    the start. Owners can open it from the meeting page until at least
    ``available_until`` (six months after the meeting); the portal never
    removes it. A corrected link is a new row, shown with the first."""

    meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="recordings"
    )
    url = models.URLField(max_length=500)
    announced = models.BooleanField()
    available_until = models.DateField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-added_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(announced=True), name="governance_recording_announced"
            )
        ]


class AmendmentReviewer(ScopedAppendOnlyModel):
    """§ 5306(a)(6)(ii): the independent reviewer the board names for one
    Bylaws amendment vote (owner decision 2026-12-11: named per vote, never
    a board member or the manager). Absentee ballots go to this person by
    the start of the meeting. Named before voting opens; one per vote."""

    scope_person_path = "person"

    vote = models.OneToOneField(
        "governance.Vote", on_delete=models.PROTECT, related_name="amendment_reviewer"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    named_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    named_at = models.DateTimeField(default=timezone.now)


class AmendmentReviewCertificate(AppendOnlyModel):
    """The reviewer certified the absentee count of a Bylaws amendment vote:
    the reviewer signed in, or a board member recording the reviewer's
    signed certificate (``on_paper``). Once per vote."""

    vote = models.OneToOneField(
        "governance.Vote", on_delete=models.PROTECT, related_name="amendment_certificate"
    )
    absentee_ballots = models.PositiveIntegerField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    on_paper = models.BooleanField(default=False)
    certified_at = models.DateTimeField(default=timezone.now)


class QuorumAdjournment(AppendOnlyModel):
    """An owners' meeting that could not be organized for lack of a quorum,
    adjourned to a later owners' meeting (15 Pa.C.S. § 5756(a)(3)). Two in a
    row open the 68 Pa.C.S. § 5309(a)(2) fallback at the next meeting."""

    from_meeting = models.OneToOneField(
        "governance.Meeting", on_delete=models.PROTECT, related_name="quorum_adjournment"
    )
    to_meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="adjourned_from"
    )
    represented = models.PositiveIntegerField()  # homes represented when it failed
    needed = models.PositiveIntegerField()
    # § 5756(b)(2): the adjourned meeting's notice says those who attend are
    # a quorum for the matters in it (the portal adds the sentence).
    notice_states_fallback = models.BooleanField(default=False)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
