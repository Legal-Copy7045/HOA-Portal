"""Meeting rules added to 68 Pa.C.S. Chapter 53 by Act 115 of 2022.

The current text is saved in docs/reference/pa-68-5306.txt and
pa-68-5308.txt (supplied by the owner, 2026-12-11). Each rule does what the
statute requires and no more (D-STATUTE-0.95):

- § 5308(d) pre-election session: when there are more candidates than open
  board seats and a candidate asks, the association holds a session for
  owners to meet every candidate, with equal time each, at least seven days
  before the election. The portal counts "the election" from the moment
  voting opens (the earliest reading) and refuses to open voting until the
  session is scheduled early enough.
- § 5308(e) recorded meetings: unless the Bylaws say otherwise
  (rule ``meeting.recordings_allowed``), the board may record a meeting of
  the association after the presiding officer announces it at the start; the
  recording stays available to owners for at least six months. Board
  meetings are not "meetings of the association" (§ 5308(c) names the two
  separately), so only owners' meetings take a recording.
- § 5306(a)(6)(ii) Bylaws amendment votes: the vote is taken only at a
  scheduled meeting whose § 5308 notice went out at least 14 days ahead;
  absentee ballots must reach the independent reviewer by the start of the
  meeting, so online voting closes no later than the meeting starts. The
  board names the reviewer per vote, never a board member or the manager
  (owner decision 2026-12-11); the reviewer certifies the absentee count.
- § 5309(a)(2) quorum fallback: after an owners' meeting fails to reach a
  quorum at two meetings in a row (each adjourned to the next), the next
  meeting may use 15 Pa.C.S. § 5756(b) (docs/reference/pa-15-5756.txt),
  unless the Declaration or Bylaws say otherwise
  (rule ``meeting.quorum_fallback``): (b)(1) those who attend are a quorum
  for electing directors; (b)(2) where the adjournments add up to at least
  15 days and the notice says so, those who attend are a quorum for the
  matters in the notice.
"""

from __future__ import annotations

import calendar
import datetime

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core.policy import can, require
from core.scoping import system_access
from governance import vote_types
from governance.models import (
    OWNER_MEETING_KINDS,
    AmendmentReviewCertificate,
    AmendmentReviewer,
    Candidate,
    CandidateSession,
    CandidateSessionRequest,
    Election,
    ElectionState,
    Meeting,
    MeetingKind,
    MeetingRecording,
    MeetingStatus,
    QuorumAdjournment,
    Vote,
)

ACT = "68 Pa.C.S."
SESSION_CITATION = f"{ACT} § 5308(d)"
RECORDING_CITATION = f"{ACT} § 5308(e)"
AMENDMENT_CITATION = f"{ACT} § 5306(a)(6)(ii)"
NOTICE_CITATION = f"{ACT} § 5308(a)"
NOTICE_MIN_DAYS = 10  # § 5308(a): "not less than ten nor more than 60 days in advance"
NOTICE_MAX_DAYS = 60
REMOVAL_CITATION = f"{ACT} §§ 5303(f), 5308(a)"
REJECTION_CITATION = f"{ACT} § 5303(b)"
REJECTION_DAYS = 30  # § 5303(b): owners may reject a budget within 30 days of approval
SESSION_DAYS = 7  # § 5308(d): "at least seven days before the election"
RECORDING_MONTHS = 6  # § 5308(e): "no less than six months after the date of the meeting"
AMENDMENT_NOTICE_DAYS = 14  # § 5306(a)(6)(ii): "advertised 14 days in advance"
QUORUM_CITATION = f"{ACT} § 5309(a)(2); 15 Pa.C.S. § 5756(b)"
FALLBACK_FAILURES = 2  # § 5309(a)(2): "fails to meet a quorum at two subsequent meetings"
FALLBACK_DAYS = 15  # § 5756(b)(2): "periods aggregating at least 15 days"
FALLBACK_NOTICE = (
    "This meeting was adjourned for lack of a quorum. Under 68 Pa.C.S. § 5309(a)(2) and "
    "15 Pa.C.S. § 5756(b)(2), the owners who attend the adjourned meeting shall nevertheless "
    "constitute a quorum for the purpose of acting upon the matters in this notice."
)

EQUAL_TIME = (
    f"Each candidate for the board has equal time to address the owners ({SESSION_CITATION})."
)


class StatuteError(ValueError):
    pass


class NoticeNotSentYet(StatuteError):
    """The meeting's notice has not gone out yet and there is still time to send it: a step
    still to do, not a mistake (owner 2026-12-20: the red banner read like an error with the
    deadline weeks away)."""


def parse_local(text: str) -> datetime.datetime | None:
    """A datetime-local field's value in the community's time zone."""
    try:
        naive = datetime.datetime.strptime((text or "").strip(), "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return timezone.make_aware(naive)


def _local_day(value: datetime.datetime) -> str:
    return timezone.localtime(value).strftime("%B %-d, %Y %-I:%M %p")


# --- § 5308(d) pre-election session ------------------------------------------------------


def _standing(election: Election):
    return Candidate.objects.unscoped("standing: candidates").filter(
        election=election, accepted=True, withdrawn=False
    )


def contested(election: Election) -> bool:
    """More candidates than open seats (counted from accepted nominations)."""
    with system_access("candidate count"):
        return _standing(election).count() > election.seats


def requests(election: Election) -> list[CandidateSessionRequest]:
    """Requests from candidates who still stand (a request lapses if its
    candidate withdraws: the statute's request is "of one or more of the
    candidates")."""
    with system_access("session requests"):
        return list(
            CandidateSessionRequest.objects.filter(
                election=election, candidate__withdrawn=False, candidate__accepted=True
            ).select_related("candidate__person")
        )


def session_required(election: Election) -> bool:
    return bool(requests(election)) and contested(election)


def current_session(election: Election) -> CandidateSession | None:
    """The latest session scheduled for the election that is not cancelled."""
    with system_access("candidate session"):
        return (
            CandidateSession.objects.filter(election=election)
            .exclude(meeting__status=MeetingStatus.CANCELLED)
            .select_related("meeting")
            .first()
        )


def request_session(election: Election, candidate: Candidate, *, actor, request=None):
    """A candidate asks for the session: the candidate, or a board member
    recording the candidate's written request (never a board member who is
    a candidate acting for another, D87)."""
    from governance import elections

    if candidate.election_id != election.pk:
        raise StatuteError("That candidate is not in this election.")
    basis = {}
    if not elections._acts_for_nominee(actor, candidate):
        basis = elections.refuse_candidate(
            actor,
            election,
            action="sessionask",
            request=request,
            error=StatuteError,
            message=elections.NOMINEES_REFUSAL,
        )
    try:
        with transaction.atomic():
            # The same lock as opening the voting: a request is either seen by it or
            # refused because voting has opened, never taken and missed.
            state = (Election.objects.select_for_update().values_list("state", flat=True)).get(
                pk=election.pk
            )
            if state != ElectionState.NOMINATIONS:
                raise StatuteError("Voting has opened: ask before voting opens.")
            candidate.refresh_from_db(fields=["withdrawn", "accepted"])
            if candidate.withdrawn or not candidate.accepted:
                raise StatuteError("Only a candidate who has accepted the nomination can ask.")
            row = CandidateSessionRequest.objects.create(
                election=election, candidate=candidate, recorded_by=actor
            )
    except IntegrityError as exc:
        raise StatuteError("This candidate has already asked for the session.") from exc
    record_event(
        "election.session_requested",
        actor=actor,
        request=request,
        target=election,
        metadata={"candidate_id": candidate.pk, "contested": contested(election), **basis},
    )
    return row


def schedule_session(
    election: Election, *, starts_at, location="", join_url="", actor, request=None
) -> CandidateSession:
    """The board schedules the session as a special owners' meeting: on the
    community calendar, noticed like any owners' meeting, its agenda giving
    every candidate equal time."""
    from governance import elections
    from governance.services import create_meeting

    require(actor, "vote.manage")
    require(actor, "meeting.manage")
    basis = elections.refuse_candidate(actor, election, action="sessionset", request=request)
    if election.state != ElectionState.NOMINATIONS:
        raise StatuteError("Voting has opened: the session had to come first.")
    if not requests(election):
        raise StatuteError("No candidate has asked for a session.")
    if starts_at is None or starts_at <= timezone.now():
        raise StatuteError("Choose a time in the future for the session.")
    session = current_session(election)
    if session is not None:
        raise StatuteError(
            "A session is already scheduled. Cancel that meeting first to choose another time."
        )
    with system_access("candidate names"):
        names = [c.person.display_name for c in _standing(election).select_related("person")]
    agenda = "\n".join(
        ["Meet the candidates for the board.", EQUAL_TIME, ""] + [f"- {name}" for name in names]
    )
    with transaction.atomic():
        meeting = create_meeting(
            title=f"Meet the candidates: {election.title}"[:200],
            kind=MeetingKind.SPECIAL,
            starts_at=starts_at,
            location=location,
            join_url=join_url,
            agenda=agenda,
            actor=actor,
            request=request,
        )
        row = CandidateSession.objects.create(
            election=election, meeting=meeting, scheduled_by=actor
        )
    record_event(
        "election.session_scheduled",
        actor=actor,
        request=request,
        target=election,
        metadata={"meeting_id": meeting.pk, **basis},
    )
    return row


def earliest_voting(election: Election) -> datetime.datetime | None:
    """When voting may open at the earliest under § 5308(d), or None when
    no session is needed or none is scheduled yet."""
    session = current_session(election)
    if session is None:
        return None
    return session.meeting.starts_at + datetime.timedelta(days=SESSION_DAYS)


def check_before_voting(election: Election, start: datetime.datetime) -> None:
    """Refuse to open voting (at ``start``) while a requested session is not
    held at least seven days before it."""
    if not session_required(election):
        return
    session = current_session(election)
    if session is None:
        raise StatuteError(
            "A candidate asked for a meet-the-candidates session and there are more "
            f"candidates than seats. Schedule it at least {SESSION_DAYS} days before voting "
            f"opens ({SESSION_CITATION})."
        )
    earliest = session.meeting.starts_at + datetime.timedelta(days=SESSION_DAYS)
    if start < earliest:
        raise StatuteError(
            f"The meet-the-candidates session is on {_local_day(session.meeting.starts_at)}. "
            f"Voting can open {SESSION_DAYS} days after it, on {_local_day(earliest)} or "
            f"later ({SESSION_CITATION})."
        )


# --- § 5308(e) recorded meetings ---------------------------------------------------------


def add_months(day: datetime.date, months: int) -> datetime.date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def may_record(meeting: Meeting) -> bool:
    """Owners' meetings only, unless the Bylaws forbid recording."""
    return meeting.kind in OWNER_MEETING_KINDS and bool(rule("meeting.recordings_allowed"))


def recordings(meeting: Meeting) -> list[MeetingRecording]:
    with system_access("meeting recordings"):
        return list(MeetingRecording.objects.filter(meeting=meeting))


def add_recording(
    meeting: Meeting, *, url: str, announced: bool, actor, request=None
) -> MeetingRecording:
    """The board adds the link to a recording of an owners' meeting. It stays
    on the meeting page for owners; the portal never removes it, and the
    page shows the date it must stay available until."""
    from django.core.exceptions import ValidationError

    from comms.calendar_links import clean_join_url

    require(actor, "meeting.manage")
    if meeting.kind not in OWNER_MEETING_KINDS:
        raise StatuteError(
            "Only meetings of the association (annual or special owners' meetings) take a "
            f"recording under {RECORDING_CITATION}."
        )
    if not rule("meeting.recordings_allowed"):
        raise StatuteError(
            "Your governing rules say the Bylaws do not allow recording owners' meetings."
        )
    if meeting.status == MeetingStatus.CANCELLED or meeting.starts_at > timezone.now():
        raise StatuteError("Add a recording after the meeting has started.")
    if not announced:
        raise StatuteError(
            "A meeting may be recorded only if the presiding officer announced it at the "
            f"start ({RECORDING_CITATION}). Confirm the announcement was made."
        )
    try:
        url = clean_join_url(url)
    except ValidationError as exc:
        raise StatuteError("Enter the full link to the recording, starting with https://.") from exc
    if not url:
        raise StatuteError("Enter the link to the recording.")
    from governance import live_meeting

    # Six months from the day it was held, not the one planned (#681).
    day = live_meeting.board_day(meeting)
    row = MeetingRecording.objects.create(
        meeting=meeting,
        url=url,
        announced=True,
        available_until=add_months(day, RECORDING_MONTHS),
        added_by=actor,
    )
    record_event(
        "meeting.recording_added",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"available_until": row.available_until.isoformat()},
    )
    return row


# --- § 5306(a)(6)(ii) Bylaws amendment votes ---------------------------------------------


def on_amendment_ballot(vote: Vote) -> bool:
    """Whether the vote counts one question of an amendment ballot (owner
    2026-12-18): a Declaration or Bylaws amendment that follows the same
    meeting rules as a Bylaws amendment vote (owner's choice: meeting plus
    mail and online ballots, closing when the meeting starts)."""
    from governance.models_amendments import Amendment

    if not vote.pk:
        return False
    with system_access("amendment ballot of a vote"):
        return Amendment.objects.filter(vote_id=vote.pk).exists()


def takes_amendment(meeting) -> bool:
    """The meeting votes on an amendment of the Declaration or the Bylaws."""
    from governance.models_amendments import AmendmentBallot

    if not meeting.pk:
        return False
    with system_access("amendments at a meeting"):
        return (
            AmendmentBallot.objects.filter(meeting=meeting).exists()
            or Vote.objects.filter(meeting=meeting)
            .filter(Q(amends_bylaws=True) | Q(vote_type__in=vote_types.AMENDMENTS))
            .exists()
        )


def notice_deadline(meeting, days: int = AMENDMENT_NOTICE_DAYS) -> datetime.datetime:
    """The latest time the notice of a meeting that takes an amendment (or, with its own
    ``days``, a removal) vote can go out: the end of the day that many calendar days
    before, the same day the notice step says to send it by."""
    day = timezone.localtime(days_before(meeting.starts_at, days))
    return day.replace(hour=23, minute=59, second=59, microsecond=0)


def days_before(moment: datetime.datetime, days: int) -> datetime.datetime:
    """The same local clock time ``days`` calendar days earlier, across a clock change."""
    local = timezone.localtime(moment)
    return timezone.make_aware(local.replace(tzinfo=None) - datetime.timedelta(days=days))


def check_amendment_meeting(
    meeting,
    closes_at: datetime.datetime | None,
    *,
    noun: str = "vote to amend the Bylaws",
    short: str = "Bylaws amendment vote",
    days: int = AMENDMENT_NOTICE_DAYS,
    citation: str = AMENDMENT_CITATION,
    matters=(),
) -> None:
    """The meeting rules of § 5306(a)(6)(ii): a scheduled owners' meeting,
    its notice given at least 14 days before it (``days``: a removal vote's
    own notice) and naming what is voted on (``matters``, keys of
    ``services.notice_matters``), and absentee ballots closing no later than
    it starts."""
    from governance.services import notice_given_at, notice_unnamed

    if meeting is None or meeting.kind not in OWNER_MEETING_KINDS:
        raise StatuteError(
            f"A {noun} may be taken only at a scheduled owners' meeting "
            f"({citation}). Choose the meeting."
        )
    if meeting.status != MeetingStatus.SCHEDULED:
        raise StatuteError(f"The meeting for this {short} is not scheduled.")
    latest_notice = notice_deadline(meeting, days)
    if set(matters) & set(notice_unnamed(meeting)):
        raise (NoticeNotSentYet if timezone.now() <= latest_notice else StatuteError)(
            f"No notice given to the owners names this {short}: the meeting's notice doesn't name "
            "it, or its letters were closed as not sent. "
            "Send a second notice from the meeting's page: it has to go out by "
            f"{_local_day(latest_notice)}, at least {days} days before the meeting ({citation})."
        )
    given = notice_given_at(meeting, matters)
    if given is None and meeting.notice_sent_at is not None:
        # Notice by mail counts from the day the letters are mailed (§ 5308(b)).
        wait = (
            "Letters with the meeting's notice are not recorded as mailed yet, and owners who "
            "get it by mail have notice only from that day. Mail them and mark them mailed by "
            f"{_local_day(latest_notice)}, at least {days} days before the "
            f"meeting ({citation})."
        )
        raise (NoticeNotSentYet if timezone.now() <= latest_notice else StatuteError)(wait)
    if given is None and timezone.now() <= latest_notice:
        raise NoticeNotSentYet(
            f"Send the meeting's notice first, then open voting. It has to go out by "
            f"{_local_day(latest_notice)}, at least {days} days before the "
            f"meeting ({citation})."
        )
    if given is None or given > latest_notice:
        raise StatuteError(
            f"The meeting's notice must go out at least {days} days before "
            f"the meeting, by {_local_day(latest_notice)} ({citation})."
        )
    if closes_at is not None and closes_at > meeting.starts_at:
        raise StatuteError(
            "Absentee ballots must be in by the start of the meeting "
            f"({citation}). Close online voting by {_local_day(meeting.starts_at)}."
        )


def check_amendment_vote(
    vote: Vote, closes_at: datetime.datetime | None, *, opening: bool = True
) -> None:
    """Before a Bylaws amendment vote opens: it belongs to a scheduled
    owners' meeting, that meeting's notice went out at least 14 days before
    it, and absentee (online) ballots close no later than the meeting
    starts. A question of an amendment ballot follows the same rules,
    whichever document it changes. A plain vote to amend the Declaration or
    to remove a director also belongs to a noticed owners' meeting; only the
    independent reviewer is the Bylaws vote's own."""
    on_ballot = on_amendment_ballot(vote)
    if on_ballot:
        with system_access("amendment of a vote"):
            matters = [f"amendment:{vote.amendment.pk}"]
    else:
        matters = [f"vote:{vote.pk}"]
    if not (vote.amends_bylaws or on_ballot):
        if vote.vote_type == vote_types.DECLARATION:
            # Declaration § 13.1: "at a meeting of all Lot Owners after written notice";
            # the owner chose the Bylaws rules for these too (2026-12-18).
            check_amendment_meeting(
                vote.meeting,
                closes_at,
                noun="vote to amend the Declaration",
                short="Declaration amendment vote",
                matters=matters,
            )
        elif vote.vote_type == vote_types.REMOVAL:
            from governance.services import required_notice

            days = required_notice(vote.meeting)[0] if vote.meeting else None
            check_amendment_meeting(
                vote.meeting,
                closes_at,
                noun="vote to remove a director",
                short="removal vote",
                days=days or NOTICE_MIN_DAYS,
                citation=REMOVAL_CITATION,
                matters=matters,
            )
        return
    if on_ballot:
        check_amendment_meeting(
            vote.meeting,
            closes_at,
            noun="amendment ballot",
            short="amendment ballot",
            matters=matters,
        )
    else:
        check_amendment_meeting(vote.meeting, closes_at, matters=matters)
    named = reviewer(vote)
    if named is None:
        raise StatuteError(
            "Name the independent reviewer who receives the absentee ballots before voting "
            f"opens ({AMENDMENT_CITATION})."
        )
    # Independent on the day voting opens too, not only on the day they were named. (Once it
    # is open a longer deadline changes nothing about them; certifying checks again.)
    why = _not_independent(named.person) if opening else ""
    if why:
        raise StatuteError(
            f"{why} {named.person.display_name} was named for this vote, and a vote's reviewer "
            "can't be replaced: make the vote again and name another owner."
        )


def held_at_meeting(vote: Vote) -> bool:
    """A vote taken only at a noticed owners' meeting (its rules hold until it closes)."""
    return (
        vote.amends_bylaws or vote.vote_type in vote_types.AT_MEETING or on_amendment_ballot(vote)
    )


def rejection_deadline() -> datetime.date | None:
    """The last day owners may reject the budget the board adopted last (§ 5303(b):
    "within 30 days after approval"), or None without an adopted budget."""
    from ledger.services import last_budget_adopted_on

    adopted = last_budget_adopted_on()
    return None if adopted is None else adopted + datetime.timedelta(days=REJECTION_DAYS)


def check_rejection_window(vote: Vote, closes_at: datetime.datetime | None) -> None:
    """A vote to reject the adopted budget closes within the owners' 30 days."""
    if vote.vote_type != "budget_rejection" or closes_at is None:
        return
    last = rejection_deadline()
    # Closing at midnight ends the day before.
    if last is not None and timezone.localdate(closes_at - datetime.timedelta(seconds=1)) > last:
        raise StatuteError(
            "Owners can reject a budget only within 30 days after the board approves it "
            f"({REJECTION_CITATION}): this vote has to close by {last:%B} {last.day}, {last.year}."
        )


def reviewer(vote: Vote) -> AmendmentReviewer | None:
    """Who certifies this vote's count. The record names the one chosen before voting
    opened and is never changed; on an amendment ballot whose teller was replaced since
    (``amendments.name_teller``), ``person`` is the teller now."""
    from governance.models_amendments import Amendment

    with system_access("amendment reviewer"):
        row = (
            AmendmentReviewer.objects.unscoped("reviewer: amendment reviewers")
            .filter(vote=vote)
            .select_related("person")
            .first()
        )
        if row is None:
            return None
        on_ballot = Amendment.objects.filter(vote=vote).select_related("ballot__teller").first()
    if on_ballot is not None and on_ballot.ballot.teller_id not in (None, row.person_id):
        row.person = on_ballot.ballot.teller
    return row


def meeting_problem(meeting: Meeting | None) -> str:
    """Why a vote taken only at this owners' meeting has no result to certify ("" when it
    has): the count stands only if the meeting takes place (D-AMEND-MEETING-HELD)."""
    from governance.models_live import LiveMeeting

    if meeting is None or meeting.status == MeetingStatus.HELD:
        return ""
    if meeting.status == MeetingStatus.CANCELLED:
        return (
            "The owners' meeting for this vote was canceled, so the vote has no result. "
            "Put it on the ballot of a new meeting."
        )
    with system_access("amendment vote: the meeting is running"):
        if LiveMeeting.objects.filter(meeting=meeting, ended_at__isnull=True).exists():
            return ""
    return (
        "The count is certified once the owners' meeting has started. Ask the board to start "
        "it on its live page, or to mark it held if it has taken place."
    )


def certificate(vote: Vote) -> AmendmentReviewCertificate | None:
    with system_access("amendment certificate"):
        return AmendmentReviewCertificate.objects.filter(vote=vote).first()


def _not_independent(person) -> str:
    """Why a person cannot be the independent reviewer, or ''."""
    from core import policy

    roles = policy._roles_of_person(person, timezone.localdate(), user_id=person.user_id)
    if policy.BOARD in roles.groups:
        return "A board member cannot be the independent reviewer."
    if policy.MANAGER in roles.groups:
        return "The manager cannot be the independent reviewer."
    return ""


def name_reviewer(vote: Vote, *, person, actor, request=None) -> AmendmentReviewer:
    """The board names the independent reviewer for one Bylaws amendment
    vote, before it opens (owner decision 2026-12-11)."""
    from governance.models import VoteStatus

    require(actor, "vote.manage")
    if not vote.amends_bylaws:
        raise StatuteError("Only a vote to amend the Bylaws has an independent reviewer.")
    if vote.status != VoteStatus.DRAFT:
        raise StatuteError("Name the reviewer before voting opens.")
    why = _not_independent(person)
    if why:
        raise StatuteError(why)
    if person.pk not in {r["pk"] for r in reviewer_choices()}:
        # 0.95.0 review EXP-002: only the current owners the page offers.
        raise StatuteError("Choose a current owner who is neither on the board nor the manager.")
    try:
        with transaction.atomic():
            row = AmendmentReviewer.objects.unscoped("name reviewer: amendment reviewers").create(
                vote=vote, person=person, named_by=actor
            )
    except IntegrityError as exc:
        raise StatuteError("This vote already has its reviewer.") from exc
    record_event("vote.reviewer_named", actor=actor, request=request, target=vote, metadata={})
    return row


def certify_absentee(
    vote: Vote, *, absentee_ballots: int, actor, on_paper: bool = False, request=None
) -> AmendmentReviewCertificate:
    """The reviewer certifies the absentee count once online voting has
    closed: signed in as themselves, or a board member records the
    reviewer's signed certificate (``on_paper``)."""
    from governance import elections

    row = reviewer(vote)
    if row is None:
        raise StatuteError("This vote has no independent reviewer.")
    if certificate(vote) is not None:
        raise StatuteError("The absentee count is already certified.")
    me = elections._person(actor)
    is_reviewer = me is not None and me.pk == row.person_id
    # 0.95.0 review SEC-001/EXP-004: still independent when certifying.
    why = _not_independent(row.person)
    if why:
        raise StatuteError(why)
    if on_paper or not is_reviewer:
        require(actor, "vote.manage")
        on_paper = True
        login = row.person.user
        if login is not None and login.is_active:
            # 0.95.0 review EXP-003/BUG-003 (owner's choice 2026-12-11):
            # a board member records the paper certificate only for a reviewer
            # who has no portal login; one who has certifies themselves.
            raise StatuteError(
                "The independent reviewer has a portal login: they certify the count themselves."
            )
    if vote.closes_at is None or vote.closes_at > timezone.now():
        raise StatuteError("The absentee count is certified after online voting closes.")
    if problem := meeting_problem(vote.meeting):
        raise StatuteError(problem)
    if absentee_ballots < 0:
        raise StatuteError("Enter the number of absentee ballots.")
    try:
        with transaction.atomic():
            cert = AmendmentReviewCertificate.objects.create(
                vote=vote,
                absentee_ballots=absentee_ballots,
                recorded_by=actor,
                on_paper=on_paper,
            )
    except IntegrityError as exc:
        raise StatuteError("The absentee count is already certified.") from exc
    record_event(
        "vote.absentee_certified",
        actor=actor,
        request=request,
        target=vote,
        metadata={"ballots": absentee_ballots, "on_paper": on_paper},
    )
    return cert


def reviewer_choices() -> list[dict]:
    """Current owners who are neither on the board nor the manager."""
    from governance.election_views import _owner_choices

    with system_access("reviewer choices"):
        people = {p.pk: p for p in _people([row["pk"] for row in _owner_choices()])}
    return [
        row
        for row in _owner_choices()
        if row["pk"] in people and not _not_independent(people[row["pk"]])
    ]


def _people(ids):
    from community.models import Person

    return Person.objects.filter(pk__in=ids)


def amendment_context(vote: Vote, user) -> dict:
    from governance import elections
    from governance.models import Ballot, VoteStatus

    row = reviewer(vote)
    cert = certificate(vote)
    manage = can(user, "vote.manage")
    me = elections._person(user)
    is_reviewer = row is not None and me is not None and me.pk == row.person_id
    closed = vote.closes_at is not None and vote.closes_at <= timezone.now()
    waits = closed and cert is None and row is not None
    problem = meeting_problem(vote.meeting) if waits else ""
    online = None
    if closed and cert is None and (is_reviewer or manage):
        with system_access("absentee count"):
            online = Ballot.objects.unscoped("amendment context: ballots").filter(vote=vote).count()
    return {
        "amendment": {
            "citation": AMENDMENT_CITATION,
            "reviewer": row,
            "certificate": cert,
            "choices": reviewer_choices()
            if manage and row is None and vote.status == VoteStatus.DRAFT
            else [],
            "certify": waits and not problem and (is_reviewer or manage),
            "meeting_problem": problem,
            "is_reviewer": is_reviewer,
            "online_ballots": online,
        }
    }


# --- § 5309(a)(2) quorum fallback ----------------------------------------------------------


def fallback_allowed() -> bool:
    return bool(rule("meeting.quorum_fallback"))


def _chain(meeting: Meeting) -> list[QuorumAdjournment]:
    """The adjournments for lack of a quorum that led to ``meeting``, latest
    first (each failed meeting adjourned to the next)."""
    out: list[QuorumAdjournment] = []
    current = meeting
    with system_access("quorum adjournments"):
        while True:
            row = (
                QuorumAdjournment.objects.filter(to_meeting=current)
                .select_related("from_meeting")
                .first()
            )
            if row is None or len(out) > 50:
                return out
            out.append(row)
            current = row.from_meeting


def _days_between(first: Meeting, later: Meeting) -> int:
    """Calendar days between two meetings, whatever their hours and the clock changes."""
    return (timezone.localdate(later.starts_at) - timezone.localdate(first.starts_at)).days


def fallback(meeting: Meeting) -> dict:
    """What § 5309(a)(2) allows at this meeting: ``elect`` (§ 5756(b)(1):
    those who attend are a quorum for electing directors) and ``notice``
    (§ 5756(b)(2): those who attend are a quorum for the matters in the
    notice, when the adjournments add up to 15 days and the notice says so)."""
    from governance.services import notice_given_at

    chain = _chain(meeting)
    applies = len(chain) >= FALLBACK_FAILURES and fallback_allowed()
    days = 0
    if chain:
        days = _days_between(chain[-1].from_meeting, meeting)
    return {
        "failures": len(chain),
        "applies": applies,
        "elect": applies,
        # The notice "says so" only once it has gone out with the sentence.
        "notice": applies
        and days >= FALLBACK_DAYS
        and chain[0].notice_states_fallback
        and notice_given_at(meeting) is not None,
        "days": days,
        "citation": QUORUM_CITATION,
    }


def _notice_drafted(meeting: Meeting) -> bool:
    """A notice already drafted keeps the words it was drafted with, so the
    § 5756(b)(2) sentence can't be promised for it (0.95.0 review BUG-001)."""
    from governance.services import notice_status

    return notice_status(meeting) is not None


def check_cancel(meeting: Meeting, *, actor) -> None:
    """Before a meeting is cancelled (0.95.0 review BUG-002, BUG-005): a
    meet-the-candidates session is cancelled only by someone who may schedule
    it and only before voting is set; a meeting holding an open Bylaws
    amendment vote is not cancelled under it."""
    from governance import elections
    from governance.models import Vote, VoteStatus

    with system_access("meeting cancel checks"):
        session = (
            CandidateSession.objects.filter(meeting=meeting).select_related("election").first()
        )
        amendment = (
            Vote.objects.filter(meeting=meeting, status=VoteStatus.OPEN)
            .filter(
                Q(amends_bylaws=True)
                | Q(amendment__isnull=False)
                | Q(vote_type__in=vote_types.AT_MEETING)
            )
            .exists()
        )
    if session is not None:
        election = session.election
        if elections.must_stand_aside(actor, election):
            raise StatuteError(
                "A candidate in the election does not cancel the meet-the-candidates session."
            )
        if election.state != ElectionState.NOMINATIONS:
            raise StatuteError(
                "Voting is already set for this election, so the meet-the-candidates session "
                f"it waits for can't be canceled ({SESSION_CITATION})."
            )
    if amendment:
        raise StatuteError(
            "A vote that can be taken only at this meeting (an amendment or a removal) is open: "
            "close it before canceling the meeting."
        )


def notice_sentence(meeting: Meeting) -> str:
    """The § 5756(b)(2) sentence for this meeting's notice, or ''."""
    with system_access("quorum adjournment"):
        row = QuorumAdjournment.objects.filter(to_meeting=meeting).first()
    if row is None or not row.notice_states_fallback:
        return ""
    return FALLBACK_NOTICE


def record_no_quorum(
    meeting: Meeting, *, to_meeting: Meeting, actor, request=None
) -> QuorumAdjournment:
    """The board records that an owners' meeting could not be organized for
    lack of a quorum and was adjourned to ``to_meeting`` (§ 5756(a)(3)).
    When this is the second failure in a row, the adjourned meeting's notice
    says those who attend are a quorum (§ 5756(b)(2)), provided its notice
    has not gone out and the gap since the first failure is at least 15
    days."""
    from governance import elections

    require(actor, "meeting.manage")
    # The board records it (D-STATUTE-0.95): it can turn on the quorum
    # fallback, so it is not the manager's data entry (0.95.0 review EXP-001).
    require(actor, "vote.manage")
    if meeting.kind not in OWNER_MEETING_KINDS or to_meeting.kind not in OWNER_MEETING_KINDS:
        raise StatuteError("Only owners' meetings are adjourned for lack of a quorum here.")
    if meeting.status == MeetingStatus.CANCELLED:
        # 0.95.0 review BUG-004: a cancelled meeting never counts as a failed quorum.
        raise StatuteError("A canceled meeting was not adjourned for lack of a quorum.")
    if meeting.starts_at > timezone.now():
        raise StatuteError("Record this once the meeting has started.")
    if to_meeting.pk == meeting.pk or to_meeting.starts_at <= meeting.starts_at:
        raise StatuteError("Adjourn to a later meeting.")
    if to_meeting.status != MeetingStatus.SCHEDULED:
        raise StatuteError("The adjourned meeting must be scheduled.")
    if not elections.without_candidate_sessions(Meeting.objects.filter(pk=to_meeting.pk)).exists():
        raise StatuteError(
            "That is a meet-the-candidates session. Adjourn to an annual or special meeting."
        )
    status = elections.quorum_status(meeting)
    if status["met"]:
        raise StatuteError("This meeting has a quorum by the check-in count.")
    # Its elections move with it, which a candidate leaves to another member (D87).
    basis = {
        e.pk: elections.refuse_candidate(
            actor,
            e,
            action="move",
            request=request,
            error=StatuteError,
            message=elections.ADJOURN_REFUSAL,
        )
        for e in elections.elections_adjourned(meeting)
    }
    chain = _chain(meeting)
    first = chain[-1].from_meeting if chain else meeting
    states = (
        len(chain) + 1 >= FALLBACK_FAILURES
        and fallback_allowed()
        and to_meeting.notice_sent_at is None
        and not _notice_drafted(to_meeting)
        and _days_between(first, to_meeting) >= FALLBACK_DAYS
    )
    try:
        with transaction.atomic():
            row = QuorumAdjournment.objects.create(
                from_meeting=meeting,
                to_meeting=to_meeting,
                represented=status["represented"],
                needed=status["needed"],
                notice_states_fallback=states,
                recorded_by=actor,
            )
            if QuorumAdjournment.objects.filter(to_meeting=to_meeting).count() > 1:
                raise StatuteError("Another meeting was already adjourned to that meeting.")
            elections.follow_adjournment(
                meeting, to_meeting, actor=actor, basis=basis, request=request
            )
    except IntegrityError as exc:
        raise StatuteError("This meeting is already recorded as adjourned.") from exc
    record_event(
        "meeting.adjourned_no_quorum",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"to_meeting_id": to_meeting.pk, "failures": len(chain) + 1},
    )
    return row


def can_request(user, election: Election) -> Candidate | None:
    """The user's own standing candidacy that has not asked yet, if any."""
    from governance import elections

    me = elections._person(user)
    if me is None or election.state != ElectionState.NOMINATIONS:
        return None
    with system_access("own candidacy"):
        mine = _standing(election).filter(person=me).first()
        if mine is None:
            return None
        if CandidateSessionRequest.objects.filter(election=election, candidate=mine).exists():
            return None
    return mine


def board_may_schedule(user, election: Election) -> bool:
    from governance import elections

    return (
        election.state == ElectionState.NOMINATIONS
        and can(user, "vote.manage")
        and can(user, "meeting.manage")
        and not elections.must_stand_aside(user, election)
    )
