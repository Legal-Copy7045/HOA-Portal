"""The guided meeting (0.71.0 part C, owner 2026-12-04; D-LIVE).

The chair starts the meeting; each serving board member checks in ("I'm
here") on their own device with a fresh passkey or authenticator check; the
board sees attendance and the live quorum. The chair moves item by item,
may amend the motion before opening the vote, opens it, and closes it. Each
member votes For, Against or Abstain on their own device and may change the
vote until the chair closes it; names are shown (an open-meeting record).
A member whose own matter it is (core/conflicts.py) is recused and cannot
vote; the manager never votes. A checked-in member who does not vote is
"present, did not vote": counted for the quorum, not for the result.

The owner-approved trade-off (D-LIVE): the one check at "I'm here"
covers that member's votes in that meeting, on that browser session only,
until the chair ends the meeting or 6 hours pass, whichever is first.
Signing out or another device needs a new check-in. The audit marks votes
cast under the meeting check-in. Nothing else is covered: money, keys and
permissions keep their own checks.

No re-check during a live meeting (D-LIVE-SESSION, owner 2026-12-13): while
the meeting is live, "I'm here" and the live screen's steps whose approval
rule asks for a fresh check (Put to an owner vote) take the session's own
sign-in instead of a new prompt, when that session used a passkey or app in
the last :data:`LIVE_SESSION_HOURS` hours, is not demo-switched, and the
meeting started at most :data:`LIVE_WINDOW_HOURS` hours ago
(:func:`live_session_covers`). Outside that, the fresh check asks as before.

Present by phone: the chair marks a member present by phone and records
the votes they say aloud (``how="recorded"``, recorded by the chair). Never
for a member who is not present (this is not proxy voting). At their next
sign-in the member confirms or disputes each one; a dispute never changes
the result, becomes a board My item and blocks the approval of those
minutes until another board member resolves it.

Executive session is a board-only phase: owners watching (and the
screen-share window) see only "Executive session: confidential matters".

Every service takes an explicit actor and checks ``core.policy``; audit
metadata is ids, flags, choices and counts only.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import Person
from core import fresh_mfa, locks, sole_board
from core.policy import SYSTEM, can, require
from core.scoping import system_access
from governance import agenda
from governance.models import (
    OWNER_MEETING_KINDS,
    AgendaItem,
    AgendaState,
    BoardDecision,
    BoardDecisionResult,
    BoardVote,
    CheckInHow,
    DecisionOutcome,
    DecisionPath,
    DisputeOutcome,
    LiveBallot,
    LiveMeeting,
    Meeting,
    MeetingCheckIn,
    MeetingKind,
    MeetingStatus,
    PhoneVoteAnswer,
    PhoneVoteDisputeResolution,
    VoteChoice,
)

CHECKIN_HOURS = 6
# D-LIVE-SESSION (owner 2026-12-13): no new prompt for the live meeting's own
# steps while it is live; the bounds that stand in for the fresh check.
LIVE_SESSION_HOURS = 12  # the session's passkey or app use at most this old (the session's age)
LIVE_WINDOW_HOURS = CHECKIN_HOURS  # never more than this long after the meeting started
START_EARLY_MINUTES = 30
SESSION_KEY = "live_meeting_checkins"
CHOICES = {
    VoteChoice.APPROVE: "For",
    VoteChoice.OBJECT: "Against",
    VoteChoice.ABSTAIN: "Abstain",
}
EXECUTIVE_LINE = agenda.EXECUTIVE_LINE

DISPUTE_RULE = "live.dispute"  # its approval rule (D181, core.approval_rules)


class LiveMeetingError(agenda.AgendaError):
    pass


class CheckInNeeded(LiveMeetingError):
    """A vote from a browser session without a valid check-in."""


# --- Reading ------------------------------------------------------------------------------------


def live_of(meeting) -> LiveMeeting | None:
    return LiveMeeting.objects.filter(meeting=meeting).first()


def held_at(meeting) -> datetime.datetime:
    """When the meeting was really held: a postponed one is started live later
    than its page planned."""
    live = live_of(meeting)
    return live.started_at if live is not None else meeting.starts_at


def board_day(meeting) -> datetime.date:
    """The day whose board the attendance, the offices and the quorum are of:
    the day it was held."""
    return timezone.localdate(held_at(meeting))


def is_running(live) -> bool:
    return live is not None and live.ended_at is None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session_token(request, meeting) -> str:
    if request is None:
        return ""
    store = request.session.get(SESSION_KEY) or {}
    value = store.get(str(meeting.pk)) if isinstance(store, dict) else None
    return value if isinstance(value, str) else ""


def _my_device_checkin(meeting, person, request) -> MeetingCheckIn | None:
    """The check-in that covers this browser session's votes: this member's,
    on this session (its token), not past its 6 hours, while the meeting
    runs. None otherwise."""
    if person is None:
        return None
    live = live_of(meeting)
    if not is_running(live):
        return None
    token = _session_token(request, meeting)
    if not token:
        return None
    now = timezone.now()
    return (
        MeetingCheckIn.objects.unscoped("my device checkin: check-ins")
        .filter(
            meeting=meeting,
            person=person,
            how=CheckInHow.DEVICE,
            token_hash=_token_hash(token),
            expires_at__gt=now,
            checked_in_at__gte=live.started_at,
        )
        .order_by("-checked_in_at", "-pk")
        .first()
    )


def _on_own_device(meeting, person, live) -> bool:
    """Whether this member has a live check-in on their own device (then
    they vote there, never by the chair's hand)."""
    return (
        MeetingCheckIn.objects.unscoped("on own device: check-ins")
        .filter(
            meeting=meeting,
            person=person,
            how=CheckInHow.DEVICE,
            expires_at__gt=timezone.now(),
            checked_in_at__gte=live.started_at,
        )
        .exists()
    )


def _checkin_ids(meeting) -> set[int]:
    """Members checked in on a device or marked present by phone since the
    meeting started (the check-ins that can carry a vote)."""
    live = live_of(meeting)
    if live is None:
        return set()
    return set(
        MeetingCheckIn.objects.unscoped("checkin ids: check-ins")
        .filter(meeting=meeting, checked_in_at__gte=live.started_at)
        .values_list("person_id", flat=True)
    )


def _arrival_ids(meeting) -> set[int]:
    """People who checked in with the meeting's QR code or were added by
    the chair (D196), less any marked "Not present" (E-3)."""
    from governance import checkin

    if not checkin.applies(meeting):
        return set()
    return checkin.arrived_person_ids(meeting)


def present_ids(meeting) -> set[int]:
    """Members present: checked in on a device, marked present by phone,
    or (0.100.x, owner 2026-12-12: "If I checked in my QR code, I should be
    marked as present") checked in with the QR code or added by the chair.
    A QR arrival counts for the quorum and the attendance; voting on one's
    own device still needs "I'm here" (D-LIVE), so an arrival who does not
    vote is "present, did not vote".

    Owner 2026-12-16: anyone the attendance log shows as having joined (the
    live page open, the portal's join link, any route) is present, and
    still counts after leaving ("presence is enough for quorum and it's
    counted even if they leave")."""
    from governance import attendance_log

    live = live_of(meeting)
    if live is None:
        return set()
    combined = _checkin_ids(meeting) | _arrival_ids(meeting) | attendance_log.present_ids(meeting)
    return combined - attendance_log.not_present_ids(meeting)


def _qr_ids(meeting) -> set[int]:
    """People who checked in with the QR code on their own device (not
    walk-ins added by the chair), less any marked "Not present"."""
    from governance import checkin
    from governance.models import ArrivalHow

    if not checkin.applies(meeting):
        return set()
    return set(
        checkin._counted(meeting).filter(how=ArrivalHow.QR).values_list("person_id", flat=True)
    )


def _device_ids(meeting, live) -> set[int]:
    return set(
        MeetingCheckIn.objects.unscoped("device ids: check-ins")
        .filter(meeting=meeting, how=CheckInHow.DEVICE, checked_in_at__gte=live.started_at)
        .values_list("person_id", flat=True)
    )


def _uses_portal(meeting, person, live) -> bool:
    """The member checked in themselves, on their own device: "I'm here" or
    the QR code (owner 2026-12-12). They vote there; the chair never
    records or changes their vote and never marks them present by phone."""
    from governance import attendance_log

    return (
        person.pk in _device_ids(meeting, live)
        or person.pk in _qr_ids(meeting)
        or person.pk in attendance_log.own_ids(meeting)
    )


def phone_ids(meeting) -> set[int]:
    """Members present by phone whose vote the chair may record: never one
    who checked in themselves (owner 2026-12-12)."""
    live = live_of(meeting)
    if live is None:
        return set()
    phoned = set(
        MeetingCheckIn.objects.unscoped("phone ids: check-ins")
        .filter(meeting=meeting, how=CheckInHow.PHONE, checked_in_at__gte=live.started_at)
        .values_list("person_id", flat=True)
    )
    from governance import attendance_log

    return phoned - _device_ids(meeting, live) - _qr_ids(meeting) - attendance_log.own_ids(meeting)


def quorum(meeting, eligible_ids=None) -> dict:
    """Present / needed: a majority of the members who may vote (serving
    members; on an item, those not recused)."""
    if eligible_ids is None:
        eligible_ids = [p.pk for p in agenda.serving_people()]
    present = present_ids(meeting) & set(eligible_ids)
    needed = len(eligible_ids) // 2 + 1
    return {
        "present": len(present),
        "of": len(eligible_ids),
        "needed": needed,
        "met": len(present) >= needed,
    }


def open_decision(meeting) -> BoardDecision | None:
    """The vote now open at this meeting (a meeting decision with no result
    yet, opened in the live meeting)."""
    live = live_of(meeting)
    if live is None:
        return None
    return (
        BoardDecision.objects.filter(
            meeting=meeting, path=DecisionPath.MEETING, created_at__gte=live.started_at
        )
        .filter(result__isnull=True)
        .select_related("item")
        .order_by("-created_at", "-pk")
        .first()
    )


def latest_ballots(decision) -> dict[int, LiveBallot]:
    out: dict[int, LiveBallot] = {}
    for b in (
        LiveBallot.objects.unscoped("latest ballots: live ballots")
        .filter(decision=decision)
        .order_by("cast_at", "pk")
    ):
        out[b.person_id] = b
    return out


def _names(ids) -> dict[int, str]:
    with system_access("live meeting: board members' names"):
        return {p.pk: p.display_name for p in Person.objects.filter(pk__in=list(ids))}


@dataclass
class TallyRow:
    name: str
    choice: str  # For, Against, Abstain, Not voted yet, Recused, Absent
    by_phone: bool = False


@dataclass
class LiveTally:
    rows: list[TallyRow] = field(default_factory=list)
    counts: dict = field(default_factory=dict)


def live_tally(decision) -> LiveTally:
    """The open (or closed) vote by name: each eligible member's latest
    choice, recused members named as recused."""
    meeting = decision.meeting
    present = present_ids(meeting)
    phone = phone_ids(meeting)
    ballots = latest_ballots(decision)
    closed = BoardDecisionResult.objects.filter(decision=decision).exists()
    final = (
        {
            v.person_id: v
            for v in BoardVote.objects.unscoped("live tally: board votes").filter(decision=decision)
        }
        if closed
        else {}
    )
    names = _names(list(decision.eligible) + list(decision.excluded))
    rows: list[TallyRow] = []
    counts = {"For": 0, "Against": 0, "Abstain": 0}
    for pk in decision.eligible:
        if closed and pk in final:
            v = final[pk]
            word = CHOICES.get(v.choice) or v.get_choice_display()
        elif pk in ballots:
            # 0.90.0 (owner-approved mockup): while the vote is open everyone
            # sees who has voted, never what they chose.
            word = "Voted"
        elif pk in present:
            word = "Not voted yet"
        else:
            word = "Absent"
        if word in counts:
            counts[word] += 1
        rows.append(TallyRow(names.get(pk, ""), word, pk in phone))
    for pk in decision.excluded:
        rows.append(TallyRow(names.get(pk, ""), "Recused (own matter)"))
    return LiveTally(rows, counts)


# --- Permission helpers -------------------------------------------------------------------------


def _serving_person(actor):
    me = agenda._person(actor)
    if me is None or me.pk not in {p.pk for p in agenda.serving_people()}:
        raise LiveMeetingError("Only serving board members take part in the meeting.")
    return me


def _meeting_locked(meeting) -> Meeting:
    # NO KEY: a new attendance line's foreign key check never waits for it (no deadlock).
    return Meeting.objects.select_for_update(no_key=True).get(pk=meeting.pk)


def _running(meeting) -> LiveMeeting:
    # The meeting row first (Aikido hardening, 0.133): a cancel takes the same lock
    # (services.set_meeting_status), so no live step runs on a meeting being canceled.
    if _meeting_locked(meeting).status == MeetingStatus.CANCELLED:
        raise LiveMeetingError("The meeting was canceled.")
    live = LiveMeeting.objects.select_for_update().filter(meeting=meeting).first()
    if live is None:
        raise LiveMeetingError("The meeting has not been started.")
    if live.ended_at is not None:
        raise LiveMeetingError("The meeting has ended.")
    return live


def _require_chair(live, actor, request=None) -> None:
    require(actor, "agenda.decide", request=request)
    if live.chair_id != getattr(actor, "pk", None):
        raise LiveMeetingError("Only the chair can do this. Take the chair first.")


def _touch(live, **fields) -> None:
    fields["updated_at"] = timezone.now()
    LiveMeeting.objects.filter(pk=live.pk).update(**fields)
    for k, v in fields.items():
        setattr(live, k, v)


def _audit(name, actor, request, meeting, **metadata) -> None:
    record_event(
        name,
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, **metadata},
    )


def _refuse_own_first(meeting, actor, request, action, *, current=False) -> None:
    """Refuse a step on the actor's own matter before the step's
    transaction opens (core.conflicts.refuse audits, then raises; inside the
    transaction the refusal's audit record would be rolled back). The item
    is the open vote's, or with ``current`` the item the meeting is on; the
    step checks again under its lock."""
    if current:
        live = live_of(meeting)
        item = live.current_item if live is not None else None
    else:
        decision = open_decision(meeting)
        item = decision.item if decision is not None else None
    if item is not None:
        agenda._refuse_own(actor, item, action, request)


def _executive_meeting(meeting) -> bool:
    return meeting.kind == MeetingKind.EXECUTIVE


# Owner 2026-12-20: "Any type of meeting should be able to be run online as well." Board
# meetings and executive sessions run with board votes on motions; an owners' meeting (annual,
# special) or a committee meeting runs its agenda, attendance, notes and minutes live, and
# decides nothing by board vote: owners vote through the meeting's own votes and elections.
BOARD_DECIDES = (MeetingKind.BOARD, MeetingKind.EXECUTIVE)
NO_BOARD_VOTES = (
    "At an owners' or committee meeting the board doesn't vote on motions here: owners vote "
    "through the meeting's votes and elections."
)


def board_decides(meeting) -> bool:
    return meeting.kind in BOARD_DECIDES


def refuse_board_vote(meeting) -> None:
    if not board_decides(meeting):
        raise LiveMeetingError(NO_BOARD_VOTES)


def _typed_items(meeting, actor, request) -> int:
    """An owners' or committee meeting's typed agenda becomes its items when it starts, so the
    chair takes them one by one (a board meeting's typed lines become items when it is
    scheduled, minutes_item.add_standard_items). Not "added at the meeting": they were in the
    notice. Returns how many were added."""
    if agenda.meeting_items(meeting):
        return 0
    intro, lines = agenda.text_agenda(meeting.agenda)
    if not lines:
        return 0
    for line in lines:
        item = agenda.add_item(
            title=line[:200],
            kind=agenda.PROCEDURAL_KIND,
            meeting=meeting,
            needs_decision=False,
            actor=actor,
            request=request,
        )
        agenda._items().filter(pk=item.pk).update(added_at_meeting=False)
    Meeting.objects.filter(pk=meeting.pk).update(agenda=intro)
    return len(lines)


# --- The chair's steps --------------------------------------------------------------------------


def start(meeting, *, actor, request=None) -> LiveMeeting:
    """A serving board member starts the meeting and chairs it."""
    require(actor, "agenda.decide", request=request)
    _serving_person(actor)
    with transaction.atomic():
        m = _meeting_locked(meeting)
        if m.status != MeetingStatus.SCHEDULED:
            raise LiveMeetingError("Only a scheduled meeting can be started.")
        if timezone.now() < m.starts_at - datetime.timedelta(minutes=START_EARLY_MINUTES):
            raise LiveMeetingError(
                f"The meeting can be started from {START_EARLY_MINUTES} minutes before its time."
            )
        if LiveMeeting.objects.filter(meeting=m).exists():
            raise LiveMeetingError("This meeting was already started.")
        live = LiveMeeting.objects.create(
            meeting=m,
            started_by=actor,
            chair=actor,
            executive=_executive_meeting(m),
        )
        if not board_decides(m):
            _typed_items(m, actor, request)
        _audit("meeting.live_started", actor, request, m, executive=live.executive)
    return live


def take_chair(meeting, *, actor, request=None) -> None:
    """Another serving board member takes the chair (an item that is the
    chair's own matter, or the chair has left)."""
    require(actor, "agenda.decide", request=request)
    _serving_person(actor)
    with transaction.atomic():
        live = _running(meeting)
        if live.chair_id == actor.pk:
            raise LiveMeetingError("You are already the chair.")
        before = live.chair_id
        _touch(live, chair=actor)
        _audit("meeting.live_chair_taken", actor, request, meeting, from_user_id=before)


def live_session_covers(meeting, request, now=None) -> bool:
    """Whether this request's own sign-in stands in for a fresh check on a
    step of ``meeting`` (D-LIVE-SESSION): the meeting is live (started, not
    ended, at most ``LIVE_WINDOW_HOURS`` since its start), the person is
    signed in, not demo-switched, and this session used a passkey or
    authenticator app (never a password, an emailed or phone code, a
    recovery code or a method still in its 24-hour wait) within the last
    ``LIVE_SESSION_HOURS`` hours. Only the meeting's own steps ask this."""
    from core import demo_mode

    if request is None or meeting is None:
        return False
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or demo_mode.switched(request):
        return False
    live = live_of(meeting)
    if not is_running(live):
        return False
    # 0.106.0 review EXP-004: a meeting marked held or canceled is not live for this.
    if getattr(meeting, "status", MeetingStatus.SCHEDULED) != MeetingStatus.SCHEDULED:
        return False
    now = timezone.now() if now is None else now
    if now - live.started_at >= datetime.timedelta(hours=LIVE_WINDOW_HOURS):
        return False
    found = fresh_mfa.last_factor(request)
    if found is None:
        return False
    age = now.timestamp() - found[0]
    return 0 <= age < LIVE_SESSION_HOURS * 3600


LIVE_SESSION, FRESH = "live_session", "fresh"


def require_fresh_unless_live(meeting, request, *, rule: str = "", error=None) -> str:
    """A live meeting step's check (D-LIVE-SESSION): "live_session" when
    :func:`live_session_covers`, else the fresh check (the approval
    ``rule``'s, when given and on; else always) and "fresh" ("" when the
    rule asks for none). Raises ``error`` when the check is needed and not
    fresh; the page then asks for it as before."""
    error = error or LiveMeetingError
    if rule:
        from core import approval_rules

        # 0.106.0 review EXP-005: a rule asking for no fresh check is recorded as such.
        if not approval_rules.fresh_on(rule):
            return ""
    if live_session_covers(meeting, request):
        return LIVE_SESSION
    if rule:
        approval_rules.require_fresh(rule, request, error=error)
        return FRESH
    fresh_mfa.require(request, error=error)
    return FRESH


VOTE_CUSHION = datetime.timedelta(hours=1)


def votes_until(meeting):
    """Open page = can vote (owner 2026-12-17): a board member's voting on
    the live page lasts to the meeting's planned end plus one hour's
    cushion for an overrun."""
    return meeting.ends_at_or_default + VOTE_CUSHION


def sign_in_covers(meeting, request, now=None) -> bool:
    """Whether this browser session's own sign-in lasts the whole meeting
    (owner 2026-12-17: "check their sign-in is recent enough for the
    duration of the planned meeting and if not, have them authenticate
    before the meeting starts"): a passkey or authenticator app used in
    this session (never a password, an emailed or phone code, a recovery
    code or a method still in its wait; not demo-switched) no more than
    ``LIVE_SESSION_HOURS`` hours before the planned end plus the cushion,
    which has not passed yet."""
    from core import demo_mode

    if request is None or meeting is None:
        return False
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or demo_mode.switched(request):
        return False
    now = timezone.now() if now is None else now
    until = votes_until(meeting)
    if now >= until:
        return False
    found = fresh_mfa.last_factor(request)
    if found is None:
        return False
    at = found[0]
    if at > now.timestamp() + 60:  # never a time in the future
        return False
    if getattr(meeting, "status", MeetingStatus.SCHEDULED) != MeetingStatus.SCHEDULED:
        return False  # held or canceled: never on the session's sign-in (0.106.0 EXP-004)
    live = live_of(meeting)
    started = getattr(live, "started_at", None)
    if started is not None and now - started >= datetime.timedelta(hours=LIVE_WINDOW_HOURS):
        return False  # past the live window: a fresh check (D-LIVE-SESSION)
    return until.timestamp() - at <= LIVE_SESSION_HOURS * 3600


def _new_device_checkin(
    meeting, me, live, *, actor, request, basis: str, method: str, automatic: bool = False
):
    """The check-in row and this session's token (inside a transaction)."""
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    ends = votes_until(meeting)
    if basis == FRESH:
        # A fresh check on the page (the meeting ran past its cushion, or
        # the sign-in was older): the same cushion from now.
        # Never more than CHECKIN_HOURS from the check itself (0.131 review
        # EXP-001: a meeting whose planned end is days away).
        ends = min(max(ends, now + VOTE_CUSHION), now + datetime.timedelta(hours=CHECKIN_HOURS))
    else:
        # Let through on the session's own sign-in: never past the meeting's
        # live window (0.106.0 review EXP-002, D-LIVE-SESSION).
        ends = min(ends, live.started_at + datetime.timedelta(hours=LIVE_WINDOW_HOURS))
    checkin = MeetingCheckIn.objects.unscoped("new device checkin: check-ins").create(
        meeting=meeting,
        person=me,
        how=CheckInHow.DEVICE,
        token_hash=_token_hash(token),
        fresh_method=method[:16],
        basis=basis[:16],
        checked_in_at=now,
        expires_at=ends,
        recorded_by=actor,
    )
    _touch(live)
    from governance import attendance_log

    # Able to vote here means present (the attendance log, owner 2026-12-16);
    # the page itself logs the same join when it is first seen.
    attendance_log.log_join(
        meeting, me.pk, attendance_log.AttendanceHow.PAGE, actor=actor, request=request
    )
    _audit(
        "meeting.checked_in",
        actor,
        request,
        meeting,
        checkin_id=checkin.pk,
        how=CheckInHow.DEVICE,
        fresh_method=method[:16],
        basis=basis,
        automatic=automatic,
    )
    store = request.session.get(SESSION_KEY)
    store = dict(store) if isinstance(store, dict) else {}
    store[str(meeting.pk)] = token
    request.session[SESSION_KEY] = store
    return checkin


# The session's own sign-in covers the meeting (owner 2026-12-17): stored with
# D-LIVE-SESSION's basis word, as before.
SIGN_IN = LIVE_SESSION


def ensure_checkin(meeting, actor, request) -> MeetingCheckIn | None:
    """Open page = can vote (owner 2026-12-17, supersedes "I'm here"): a
    serving board member with the live page open is able to vote, with no
    extra step, while their session's sign-in lasts to the planned end
    plus the cushion (``sign_in_covers``). Called on each view of the live
    page and before a vote, so a session that lost its token (the chair's
    intermittent loss on the PR walk, 0.123) is covered again at once.
    None when the member must confirm it's them first (the page asks, before
    the meeting starts or when they open it)."""
    if request is None or actor is None or not getattr(actor, "is_authenticated", False):
        return None
    # The board's own permission for voting on a device (0.131 review
    # EXP-002: a narrowed meeting.check_in is honored).
    if not can(actor, "meeting.check_in") or not can(actor, "agenda.decide"):
        return None
    me = agenda._person(actor)
    if me is None or me.pk not in {p.pk for p in agenda.serving_people()}:
        return None
    found = _my_device_checkin(meeting, me, request)
    if found is not None:
        return found
    if not sign_in_covers(meeting, request):
        return None
    last = fresh_mfa.last_factor(request)
    method = last[1] if last else ""
    with transaction.atomic():
        # The live row's lock only, the same order as a vote (0.131 review
        # BUG-003), and look again once it is held (BUG-009).
        try:
            live = _running(meeting)
        except LiveMeetingError:
            return None
        found = _my_device_checkin(meeting, me, request)
        if found is not None:
            return found
        checkin = _new_device_checkin(
            meeting,
            me,
            live,
            actor=actor,
            request=request,
            basis=SIGN_IN,
            method=method,
            automatic=True,
        )
    return checkin


def confirm_for_meeting(meeting, *, actor, request) -> str:
    """ "Confirm it's you for this meeting" (owner 2026-12-17): a serving
    board member whose sign-in won't last the meeting uses their passkey or
    authenticator app now, on the live page, before the meeting starts (or
    when they open it), never mid-agenda. The fresh check renews the
    session's sign-in (the prompt and the return are the usual fresh-check
    path); while the meeting runs they are then able to vote on this
    device. Returns "fresh" or "covered"."""
    require(actor, "meeting.check_in", request=request)
    me = _serving_person(actor)
    if request is None:
        raise LiveMeetingError("Confirm it's you on your own device.")
    if not sign_in_covers(meeting, request):
        fresh_mfa.require(request, error=LiveMeetingError)
    _audit("meeting.sign_in_confirmed", actor, request, meeting)
    if is_running(live_of(meeting)) and _my_device_checkin(meeting, me, request) is None:
        found = fresh_mfa.last_factor(request)
        method = (fresh_mfa.fresh_type(request) or (found[1] if found else ""))[:16]
        basis = FRESH if fresh_mfa.is_fresh(request) else SIGN_IN
        with transaction.atomic():
            live = _running(meeting)
            if _my_device_checkin(meeting, me, request) is None:
                _new_device_checkin(
                    meeting, me, live, actor=actor, request=request, basis=basis, method=method
                )
        return "covered"
    if not is_running(live_of(meeting)) and not sign_in_covers(meeting, request):
        # Confirmed, but too long before the planned end to last it (0.131
        # review BUG-008): the page keeps asking; say when it will count.
        return "early"
    return "covered"


def check_in(meeting, *, actor, request) -> MeetingCheckIn:
    """The old "I'm here" (kept for a page open before this release):
    confirms it's them (``confirm_for_meeting``) and returns the check-in
    that covers this session's votes."""
    confirm_for_meeting(meeting, actor=actor, request=request)
    checkin = _my_device_checkin(meeting, _serving_person(actor), request)
    if checkin is None:
        raise LiveMeetingError("The meeting has not started yet: you can vote once it starts.")
    return checkin


def mark_present_by_phone(meeting, person, *, actor, request=None) -> MeetingCheckIn:
    """The chair marks a serving member present by phone (on the call, not
    able to use the portal). Never oneself."""
    from governance import attendance_log

    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        if person.pk not in {p.pk for p in agenda.serving_people()}:
            raise LiveMeetingError("Only a serving board member can be marked present.")
        if person.user_id == actor.pk:
            raise LiveMeetingError("Check yourself in on your own device.")
        # After "Not present" the chair may mark them again.
        if (
            person.pk not in attendance_log.not_present_ids(meeting)
            and MeetingCheckIn.objects.unscoped("mark present by phone: check-ins")
            .filter(
                meeting=meeting,
                person=person,
                how=CheckInHow.PHONE,
                checked_in_at__gte=live.started_at,
            )
            .exists()
        ):
            raise LiveMeetingError("Already marked present by phone.")
        if _uses_portal(meeting, person, live):
            raise LiveMeetingError("This member checked in on their own device: they vote there.")
        checkin = MeetingCheckIn.objects.unscoped("mark present by phone: check-ins").create(
            meeting=meeting, person=person, how=CheckInHow.PHONE, recorded_by=actor
        )
        _touch(live)
        attendance_log.log_join(
            meeting,
            person.pk,
            attendance_log.AttendanceHow.PHONE,
            where=attendance_log.AttendanceWhere.PHONE,
            actor=actor,
            request=request,
            own=False,
        )
        _audit(
            "meeting.checked_in",
            actor,
            request,
            meeting,
            checkin_id=checkin.pk,
            how=CheckInHow.PHONE,
            person_id=person.pk,
        )
    return checkin


def _as_id(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _item_on_meeting(meeting, item_id) -> AgendaItem:
    item_id = _as_id(item_id)
    item = (
        agenda._items().filter(pk=item_id, meeting=meeting).first() if item_id is not None else None
    )
    if item is None or item.state == AgendaState.WITHDRAWN:
        raise LiveMeetingError("Choose an item on this meeting's agenda.")
    return item


def set_current_item(meeting, item_id, *, actor, request=None) -> AgendaItem:
    """The chair moves to an item. A private item only in executive session;
    a public one only in the open session."""
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        if open_decision(meeting) is not None:
            raise LiveMeetingError("Close the open vote first.")
        item = _item_on_meeting(meeting, item_id)
        if item.private and not live.executive and not _executive_meeting(meeting):
            # F (owner 2026-12-17): tapping a private item in the open
            # session offers "Start the executive session and take this item".
            _touch(live, offered_item=item)
            _audit("meeting.live_item_offered", actor, request, meeting, item_id=item.pk)
            return item
        if not item.private and live.executive and not _executive_meeting(meeting):
            raise LiveMeetingError("Return to the open session for a public item.")
        _touch(live, current_item=item, offered_item=None)
        _audit("meeting.live_item", actor, request, meeting, item_id=item.pk)
    return item


def take_item(meeting, item_id, *, actor, request=None) -> AgendaItem:
    """The big Next button and the offer (A, F; owner 2026-12-17): the chair
    takes this item, starting the executive session first for a private
    item (or ending it for a public one), in one step."""
    from governance import live_chair

    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        if open_decision(meeting) is not None:
            raise LiveMeetingError("Close the open vote first.")
        item = _item_on_meeting(meeting, item_id)
        if not _executive_meeting(meeting) and bool(item.private) != live.executive:
            executive = bool(item.private)
            live_chair.log_phase(meeting, executive, actor)
            _audit("meeting.live_phase", actor, request, meeting, executive=executive)
            _touch(live, executive=executive)
        _touch(live, current_item=item, offered_item=None)
        _audit("meeting.live_item", actor, request, meeting, item_id=item.pk)
    return item


def cancel_offer(meeting, *, actor, request=None) -> None:
    """ "Not yet": the chair leaves the private item for later."""
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        _touch(live, offered_item=None)


def set_phase(meeting, *, executive: bool, actor, request=None) -> None:
    """The chair starts the executive session (board only) or returns to the
    open session."""
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        if _executive_meeting(meeting):
            raise LiveMeetingError("This whole meeting is an executive session.")
        if not board_decides(meeting) and executive:
            raise LiveMeetingError("Only a board meeting has an executive session.")
        if open_decision(meeting) is not None:
            raise LiveMeetingError("Close the open vote first.")
        if bool(executive) == live.executive:
            return
        _touch(live, executive=bool(executive), current_item=None, offered_item=None)
        # 0.90.0: the minutes give the executive session's times (only).
        from governance import live_chair

        live_chair.log_phase(meeting, bool(executive), actor)
        _audit("meeting.live_phase", actor, request, meeting, executive=bool(executive))


def amend_motion(meeting, text, *, actor, request=None) -> AgendaItem:
    """The chair amends the current item's motion before opening its vote."""
    text = (text or "").strip()[:5000]
    if not text:
        raise LiveMeetingError("Write the motion.")
    _refuse_own_first(meeting, actor, request, "live_amend", current=True)
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        item = live.current_item
        if item is None:
            raise LiveMeetingError("Choose the item first.")
        if open_decision(meeting) is not None:
            raise LiveMeetingError("The vote is open: the motion can no longer change.")
        from governance import live_chair

        live_chair._refuse_once_voted(item, "its motion")
        agenda._refuse_own(actor, item, "live_amend", request)
        agenda._items().filter(pk=item.pk).update(motion_text=text, motion_reworded=True)
        _touch(live)
        _audit("meeting.live_motion_amended", actor, request, meeting, item_id=item.pk)
    item.motion_text = text
    return item


def open_vote(meeting, *, actor, request=None, text_prefix: str = "") -> BoardDecision:
    """The chair opens the vote on the current item, with its motion as it
    stands ("Ask the board to approve"). Needs the quorum of the members who
    may vote on it. ``text_prefix``: "Put to an owner vote" asks the board to
    approve sending the question (0.90.0, live_chair.ask_owner_vote)."""
    refuse_board_vote(meeting)
    _refuse_own_first(meeting, actor, request, "live_open_vote", current=True)
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        item = live.current_item
        if item is None:
            raise LiveMeetingError("Choose the item first.")
        locks.lock(AgendaItem, item.pk)
        item = agenda._items().get(pk=item.pk)
        if timezone.now() < meeting.starts_at:
            raise LiveMeetingError("Votes open once the meeting's start time has come.")
        if not item.needs_decision:
            raise LiveMeetingError("This item needs no decision.")
        # A source that can't be adopted yet (the previous minutes before
        # that meeting is held, a budget that doesn't balance): refused
        # before the vote, never stuck after it (Aikido, 0.131).
        from governance import agenda_sources

        reason = agenda_sources.blocked_reason(item)
        if reason:
            raise LiveMeetingError(reason)
        if item.state not in (AgendaState.SENT, AgendaState.VOTING, AgendaState.PROPOSED):
            raise LiveMeetingError("This item has already been decided.")
        if open_decision(meeting) is not None:
            raise LiveMeetingError("A vote is already open.")
        if agenda._open_consent(item) is not None:  # never both paths (Aikido #39)
            raise LiveMeetingError("A written consent is open for this item.")
        agenda._refuse_own(actor, item, "live_open_vote", request)
        eligible, excluded = agenda.voters(item)
        q = quorum(meeting, [p.pk for p in eligible])
        if not q["met"]:
            raise LiveMeetingError(
                f"No quorum: {q['needed']} of the {q['of']} members who may vote must be "
                f"present ({q['present']} now)."
            )
        motion = (item.motion_text or agenda.draft_motion(item)).strip()
        # Only "Put to an owner vote" may open with its words: a motion typed
        # with them would read as sent to owners when none was (Aikido, 0.133).
        try:
            agenda.refuse_owner_vote_words(motion)
            agenda.refuse_blanks(motion)
        except agenda.AgendaError as exc:
            raise LiveMeetingError(str(exc)) from exc
        decision = BoardDecision.objects.create(
            item=item,
            path=DecisionPath.MEETING,
            text=(text_prefix + motion)[:5000],
            rule="meeting",
            rule_citation=agenda.MEETING_RULE,
            meeting=meeting,
            opens_at=timezone.now(),
            eligible=[p.pk for p in eligible],
            excluded=[p.pk for p in excluded],
            documents=agenda._doc_hashes(item),
            sent_by=actor,
        )
        agenda._set_state(item, AgendaState.VOTING)
        # Taken up again after it was tabled at this meeting: no longer tabled.
        from governance.models import LiveItemWork, LiveOutcome

        LiveItemWork.objects.filter(meeting=meeting, item=item, outcome=LiveOutcome.TABLED).update(
            outcome=""
        )
        _touch(live)
        _audit(
            "meeting.vote_opened",
            actor,
            request,
            meeting,
            item_id=item.pk,
            decision_id=decision.pk,
            eligible=len(eligible),
            excluded=len(excluded),
        )
    return decision


def _voting_is_present(meeting, me, *, actor, request) -> None:
    """A member who votes on their own device is present, even if marked "Not
    present" before: otherwise the vote would count without them in the quorum."""
    from governance import attendance_log

    if me.pk in attendance_log.not_present_ids(meeting):
        attendance_log.log_join(
            meeting, me.pk, attendance_log.AttendanceHow.PAGE, actor=actor, request=request
        )


def refuse_not_present_after_voting(meeting, person_id) -> None:
    """ "Not present" would drop a member whose vote is already in the open
    vote from the quorum it is counted with: close or withdraw it first. One
    who voted in a vote closed at this meeting was here: the minutes would
    list them absent beside their vote (#446 SIR-560)."""
    if not is_running(live_of(meeting)):
        return
    _running(meeting)  # the lock every vote step takes first
    closed = BoardDecision.objects.filter(
        meeting=meeting, path=DecisionPath.MEETING, result__isnull=False
    ).exclude(result__outcome=DecisionOutcome.WITHDRAWN)
    # A vote the chair recorded by phone, which the member says was not theirs, shows nothing.
    disputed = PhoneVoteAnswer.objects.unscoped("not present: phone votes").filter(
        vote__decision__in=closed, person_id=person_id, confirmed=False
    )
    voted = (
        LiveBallot.objects.unscoped("not present: live ballots")
        .filter(decision__in=closed, person_id=person_id)
        .exclude(how="recorded", decision__in=disputed.values("vote__decision"))
    )
    if voted.exists():
        raise LiveMeetingError(
            "This member voted at this meeting, so they were present. If they left, record "
            "that they left instead."
        )
    decision = open_decision(meeting)
    if decision is None:
        return
    if person_id in latest_ballots(decision):
        raise LiveMeetingError(
            "This member has voted in the open vote. Close or withdraw the vote first."
        )


def _decision_open_for(meeting, decision_id) -> BoardDecision:
    decision = open_decision(meeting)
    if decision is None or (decision_id is not None and decision.pk != _as_id(decision_id)):
        raise LiveMeetingError("This vote is closed.")
    return decision


def cast(meeting, choice, *, decision_id=None, actor, request) -> LiveBallot:
    """A member votes (or changes their vote) on their own device, under
    their meeting check-in on this browser session."""
    require(actor, "agenda.decide", request=request)
    if choice not in CHOICES:
        raise LiveMeetingError("Choose For, Against or Abstain.")
    me = _serving_person(actor)
    with transaction.atomic():
        _running(meeting)
        decision = _decision_open_for(meeting, decision_id)
        locks.lock(BoardDecision, decision.pk)
        if BoardDecisionResult.objects.filter(decision=decision).exists():
            raise LiveMeetingError("This vote is closed.")
        if me.pk in decision.excluded or agenda._is_own(me, decision.item):
            raise LiveMeetingError("You're recused: this is your own matter.")
        if me.pk not in decision.eligible:
            raise LiveMeetingError("Only the board members asked can vote.")
        checkin = _my_device_checkin(meeting, me, request) or ensure_checkin(
            meeting, actor, request
        )
        if checkin is None or checkin.expires_at <= timezone.now():
            raise CheckInNeeded(
                "Confirm it's you first (Confirm it's you for this meeting, at the top of the "
                "page): your sign-in is too old to cover the meeting."
            )
        _voting_is_present(meeting, me, actor=actor, request=request)
        ballot = LiveBallot.objects.unscoped("cast: live ballots").create(
            decision=decision,
            person=me,
            choice=choice,
            how="own",
            recorded_by=actor,
            checkin=checkin,
        )
        _audit(
            "meeting.vote_cast",
            actor,
            request,
            meeting,
            decision_id=decision.pk,
            choice=choice,
            how="own",
            under_checkin=True,
            checkin_id=checkin.pk,
        )
    return ballot


def record_phone_vote(meeting, person, choice, *, decision_id=None, actor, request=None):
    """The chair records the vote a member present by phone says aloud.
    Never for a member who is not present by phone (not proxy voting)."""
    from governance import attendance_log

    if choice not in CHOICES:
        raise LiveMeetingError("Choose For, Against or Abstain.")
    _refuse_own_first(meeting, actor, request, "live_phone_vote")
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        decision = _decision_open_for(meeting, decision_id)
        if person.user_id == actor.pk:
            raise LiveMeetingError("Vote on your own device.")
        agenda._refuse_own(actor, decision.item, "live_phone_vote", request)
        if person.pk in decision.excluded:
            raise LiveMeetingError("This member is recused: it is their own matter.")
        if person.pk not in decision.eligible:
            raise LiveMeetingError("Only the board members asked can vote.")
        if _on_own_device(meeting, person, live) or _uses_portal(meeting, person, live):
            raise LiveMeetingError("This member checked in on their own device: they vote there.")
        if person.pk not in phone_ids(meeting) - attendance_log.not_present_ids(meeting):
            raise LiveMeetingError(
                "Only for a member marked present by phone: a member who is not present "
                "cannot vote (this is not a proxy)."
            )
        ballot = LiveBallot.objects.unscoped("record phone vote: live ballots").create(
            decision=decision, person=person, choice=choice, how="recorded", recorded_by=actor
        )
        _audit(
            "meeting.vote_cast",
            actor,
            request,
            meeting,
            decision_id=decision.pk,
            choice=choice,
            how="recorded",
            person_id=person.pk,
            under_checkin=False,
        )
    return ballot


def close_vote(meeting, *, actor, request=None) -> BoardDecisionResult:
    """The chair closes the vote: each eligible member's latest choice
    becomes their ``BoardVote``; present members who did not vote are
    "present, did not vote", the others absent. Adopted by a majority of
    the votes cast (For, Against, Abstain) once a quorum is present."""
    _refuse_own_first(meeting, actor, request, "live_close_vote")
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        decision = _decision_open_for(meeting, None)
        locks.lock(AgendaItem, decision.item_id)
        item = agenda._items().get(pk=decision.item_id)
        agenda._refuse_own(actor, item, "live_close_vote", request)
        present = present_ids(meeting)
        q = quorum(meeting, decision.eligible)
        if not q["met"]:
            raise LiveMeetingError(
                f"No quorum now: {q['needed']} of {q['of']} must be present ({q['present']} "
                "now). Wait for members to return, or withdraw the vote."
            )
        ballots = latest_ballots(decision)
        rows = []
        for pk in decision.eligible:
            b = ballots.get(pk)
            if b is not None:
                rows.append(
                    BoardVote(
                        decision=decision,
                        person_id=pk,
                        choice=b.choice,
                        how=b.how,
                        recorded_by_id=b.recorded_by_id,
                    )
                )
            else:
                rows.append(
                    BoardVote(
                        decision=decision,
                        person_id=pk,
                        choice=VoteChoice.NOT_VOTING if pk in present else VoteChoice.ABSENT,
                        how="recorded",
                        recorded_by=actor,
                    )
                )
        BoardVote.objects.unscoped("close vote: board votes").bulk_create(rows)
        t = agenda.tally(decision)
        cast_total = t["approvals"] + t["objections"] + t["abstentions"]
        outcome = (
            DecisionOutcome.ADOPTED
            if cast_total and t["approvals"] * 2 > cast_total
            else DecisionOutcome.FAILED
        )
        _audit(
            "meeting.vote_closed",
            actor,
            request,
            meeting,
            item_id=item.pk,
            decision_id=decision.pk,
            approvals=t["approvals"],
            objections=t["objections"],
            abstentions=t["abstentions"],
            not_voting=t["not_voting"],
            absent=t["absent"],
            excluded=t["excluded"],
            own_votes=sum(1 for b in ballots.values() if b.how == "own"),
            under_checkin=sum(1 for b in ballots.values() if b.checkin_id),
            by_phone=sum(1 for b in ballots.values() if b.how == "recorded"),
        )
        # 0.90.0: "Put to an owner vote": the board adopted sending the
        # question, not the matter, so the source is not applied; the owner
        # vote opens after the close.
        from governance import live_chair

        to_owners = live_chair.asked_owner_vote(meeting, item)
        agenda._close(decision, outcome, "meeting", actor, request, apply_source=not to_owners)
        _touch(live)
        # 0.90.0 review B-5: the owner vote opens in the same transaction
        # as the close; if it can't, nothing is closed.
        if to_owners:
            if outcome == DecisionOutcome.ADOPTED:
                live_chair.start_owner_vote(meeting, item, decision, actor=actor, request=request)
            else:
                live_chair.LiveItemWork.objects.filter(meeting=meeting, item=item).update(
                    owner_vote_asked=False
                )
    return BoardDecisionResult.objects.get(decision=decision)


def withdraw_vote(meeting, *, actor, request=None) -> None:
    """The chair withdraws an open vote (the quorum was lost, or the motion
    needs more work): no votes are counted; the item stays on the agenda."""
    _refuse_own_first(meeting, actor, request, "live_withdraw_vote")
    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        decision = _decision_open_for(meeting, None)
        locks.lock(AgendaItem, decision.item_id)
        item = agenda._items().get(pk=decision.item_id)
        # Withdrawing stops the board's vote on the matter: never on one's own.
        agenda._refuse_own(actor, item, "live_withdraw_vote", request)
        agenda._result(decision, DecisionOutcome.WITHDRAWN, "withdrawn", actor)
        agenda._set_state(item, AgendaState.SENT, "Vote withdrawn at the meeting; still on it")
        from governance.models import LiveItemWork

        LiveItemWork.objects.filter(meeting=meeting, item=item).update(owner_vote_asked=False)
        _touch(live)
        _audit(
            "meeting.vote_withdrawn",
            actor,
            request,
            meeting,
            item_id=item.pk,
            decision_id=decision.pk,
        )


def end(meeting, *, actor, request=None) -> None:
    """The chair ends the meeting: every check-in stops covering votes, and
    the meeting is marked held."""
    from governance import services

    with transaction.atomic():
        live = _running(meeting)
        _require_chair(live, actor, request)
        if open_decision(meeting) is not None:
            raise LiveMeetingError("Close or withdraw the open vote first.")
        # One agenda (R1): the minutes keep these numbers, tabled items too.
        _touch(
            live,
            ended_at=timezone.now(),
            ended_by=actor,
            current_item=None,
            offered_item=None,
            agenda_numbers=agenda.number_snapshot(meeting),
        )
        _audit(
            "meeting.live_ended",
            actor,
            request,
            meeting,
            present=len(present_ids(meeting)),
        )
        m = Meeting.objects.get(pk=meeting.pk)
        if m.status == MeetingStatus.SCHEDULED:
            services.set_meeting_status(m, MeetingStatus.HELD, actor=actor, request=request)


# --- Present by phone: confirm or dispute -------------------------------------------------------


def _phone_votes_qs():
    """Final votes the chair recorded for a member present by phone in a
    guided meeting."""
    return (
        BoardVote.objects.unscoped("phone votes qs: board votes")
        .filter(
            how="recorded",
            choice__in=list(CHOICES),
            decision__live_ballots__how="recorded",
        )
        .distinct()
    )


def phone_votes_to_answer(user) -> list[BoardVote]:
    """The votes the chair recorded for this member that they have not yet
    confirmed or disputed."""
    me = agenda._person(user)
    if me is None:
        return []
    return list(
        _phone_votes_qs()
        .filter(person=me, decision__live_ballots__person=me, phone_answer__isnull=True)
        .select_related("decision", "decision__item", "decision__meeting")
        .order_by("recorded_at", "pk")
    )


def answer_phone_vote(vote_id, *, confirmed: bool, note: str = "", actor, request=None):
    """The member confirms a vote the chair recorded for them, or disputes it
    with a note. Append-only; a dispute does not change the result."""
    require(actor, "agenda.decide", request=request)
    me = agenda._person(actor)
    note = (note or "").strip()[:500]
    with transaction.atomic():
        vote = (
            _phone_votes_qs()
            .select_related("decision", "decision__meeting")
            .filter(pk=vote_id, person=me)
            .first()
            if me is not None
            else None
        )
        if vote is None:
            raise LiveMeetingError("This is not a vote recorded for you.")
        if (
            not LiveBallot.objects.unscoped("answer phone vote: live ballots")
            .filter(decision=vote.decision, person=me, how="recorded")
            .exists()
        ):
            raise LiveMeetingError("This is not a vote recorded for you.")
        # The vote record's lock (vote_record.get_or_make): a dispute is either in the kept
        # PDF or timed after it, never neither (#470). Also
        # a double click: the second one is told it was answered.
        result = BoardDecisionResult.objects.filter(decision=vote.decision).first()
        if result is not None:
            locks.lock(BoardDecisionResult, result.pk)
        if (
            PhoneVoteAnswer.objects.unscoped("answer phone vote: phone votes")
            .filter(vote=vote)
            .exists()
        ):
            raise LiveMeetingError("You have already answered.")
        if not confirmed and not note:
            raise LiveMeetingError("Say what you said instead.")
        answer = PhoneVoteAnswer.objects.unscoped("answer phone vote: phone votes").create(
            vote=vote,
            meeting=vote.decision.meeting,
            person=me,
            confirmed=bool(confirmed),
            note=note,
            answered_by=actor,
        )
        _audit(
            "meeting.phone_vote_confirmed" if confirmed else "meeting.phone_vote_disputed",
            actor,
            request,
            vote.decision.meeting,
            decision_id=vote.decision_id,
            answer_id=answer.pk,
        )
    if not confirmed:
        item = vote.decision.item
        agenda._board_mail(
            [agenda._email(p) for p in agenda._readers(item) if p.pk != me.pk],
            item,
            subject=f"A vote recorded by phone on {agenda.subject_name(item)} is disputed",
            happened=(
                f"{agenda._who(actor)} says the vote the chair recorded for them by phone on "
                f"{agenda.email_name(item)} is not what they said. The result stands."
            ),
            todo=(
                "Settle it from My items (correct the minutes, or a new vote at the next "
                "meeting): the minutes of that meeting can't be approved until then."
            ),
        )
    return answer


def open_disputes(meeting=None):
    qs = PhoneVoteAnswer.objects.unscoped("open disputes: phone votes").filter(
        confirmed=False, resolution__isnull=True
    )
    if meeting is not None:
        qs = qs.filter(meeting=meeting)
    return qs.select_related("vote", "vote__decision", "vote__decision__item", "meeting")


def _own_dispute(user, item) -> bool:
    """The item is this member's own matter, open or private; the sole board member acts."""
    from core import sole_board

    return agenda.is_own_item(user, item) and not sole_board.applies(user)


def _others_can_settle(answer) -> bool:
    """A serving member who can sign in, isn't the one disputing it and whose own matter the
    item is not. When there is none, a member whose matter it is settles it as before, or the
    dispute would hold that meeting's minutes for good (as live_minutes._nobody_free has it)."""
    item = answer.vote.decision.item
    return any(
        p.user_id
        and p.user.is_active
        and p.pk != answer.person_id
        and can(p.user, "agenda.decide")
        and not _own_dispute(p.user, item)
        for p in agenda.serving_people()
    )


def disputes_waiting(user) -> list[PhoneVoteAnswer]:
    """Open disputes for a board member's My items (never their own, nor one about
    their own matter while another member can settle it)."""
    if not can(user, "agenda.decide"):
        return []
    me = agenda._person(user)
    return [
        a
        for a in open_disputes()
        if (me is None or a.person_id != me.pk)
        and not (_own_dispute(user, a.vote.decision.item) and _others_can_settle(a))
    ]


def resolve_dispute(answer_id, *, outcome: str, note: str = "", actor, request=None):
    """Another board member records how a disputed phone vote was settled:
    the minutes corrected, or a new vote at the next meeting."""
    from core import approval_rules

    require(actor, "agenda.decide", request=request)
    approval_rules.require_fresh(DISPUTE_RULE, request, error=LiveMeetingError)
    if outcome not in DisputeOutcome.values:
        raise LiveMeetingError("Choose how it was settled.")
    me = agenda._person(actor)
    # Before the transaction, so the refusal stays in the audit log (D65).
    disputed = open_disputes().filter(pk=answer_id).first()
    if disputed is not None and _others_can_settle(disputed):
        agenda._refuse_own(actor, disputed.vote.decision.item, "live_settle_dispute", request)
    with transaction.atomic():
        locks.lock(PhoneVoteAnswer, answer_id)
        answer = open_disputes().filter(pk=answer_id).first()
        if answer is None:
            raise LiveMeetingError("This dispute is already settled.")
        if me is not None and answer.person_id == me.pk:
            raise LiveMeetingError("Another board member settles your dispute.")
        resolution = PhoneVoteDisputeResolution.objects.create(
            answer=answer,
            outcome=outcome,
            note=(note or "").strip()[:500],
            resolved_by=actor,
        )
        _audit(
            "meeting.phone_dispute_resolved",
            actor,
            request,
            answer.meeting,
            answer_id=answer.pk,
            outcome=outcome,
        )
        meeting = answer.meeting
    # 0.90.0 review B-1: minutes a majority approved while this dispute was
    # open are published now that it is settled.
    from governance import live_minutes

    if not open_disputes(meeting).exists():
        live_minutes.publish_after_dispute(meeting, actor=actor, request=request)
    return resolution


def refuse_minutes_with_disputes(meeting, error) -> None:
    """Minutes can't be approved while a phone vote at that meeting is
    disputed (governance.services.approve_minutes)."""
    count = open_disputes(meeting).count()
    if count:
        raise error(
            f"{count} vote{'s' if count != 1 else ''} recorded by phone at this meeting "
            f"{'are' if count != 1 else 'is'} disputed: settle "
            f"{'them' if count != 1 else 'it'} (My items) before approving the minutes."
        )


# --- Attendance for the draft minutes ----------------------------------------------------------


def attendance(meeting, *, on: datetime.date | None = None) -> list[dict]:
    """Who was present and how (for the board page and the draft minutes).
    ``on``: the board as it was that day; the minutes give the day of the
    meeting, so a later election never changes who is listed."""
    live = live_of(meeting)
    if live is None:
        return []
    from governance import checkin

    serving = agenda.serving_people(on)
    serving_ids = {p.pk for p in serving}
    rows = {}
    for c in (
        MeetingCheckIn.objects.unscoped("attendance: check-ins")
        .filter(meeting=meeting, checked_in_at__gte=live.started_at)
        .order_by("checked_in_at", "pk")
    ):
        # A member's own check-in wins over a "present by phone" mark.
        if c.person_id not in rows or (
            c.how == CheckInHow.DEVICE and rows[c.person_id].how != CheckInHow.DEVICE
        ):
            rows[c.person_id] = c
    # 0.100.x (owner 2026-12-12): a serving member who checked in with the
    # QR code (or was added by the chair) is present, even before "I'm here".
    arrived = {}
    if checkin.applies(meeting):
        arrived = {r["person_id"]: r for r in checkin.arrivals(meeting)}
    # Aikido review (0.123.0): a member present through the live page or
    # the portal's join link (owner 2026-12-16) is Here, not Absent.
    from governance import attendance_log

    logged = attendance_log.present_ids(meeting) & serving_ids
    # The chair's "Not present" wins here too, as in the quorum.
    for pk in attendance_log.not_present_ids(meeting):
        rows.pop(pk, None)
        arrived.pop(pk, None)
    ids = serving_ids | set(rows) | (set(arrived) & serving_ids)
    names = _names(ids)
    out = []
    for pk in sorted(ids, key=lambda i: names.get(i, "")):
        c = rows.get(pk)
        a = arrived.get(pk)
        if c is not None and c.how == CheckInHow.PHONE and a is not None and not a["walk_in"]:
            c = None  # checked in with the QR code themselves: not "by phone"
        if c is not None:
            how, at = c.get_how_display(), c.checked_in_at
            mode = "phone" if c.how == CheckInHow.PHONE else "device"
        elif a is not None:
            walk_in = a["walk_in"]
            how = "Added by the chair" if walk_in else "Checked in by QR code"
            mode, at = ("walk_in" if walk_in else "qr"), a["at"]
        elif pk in logged:
            how, mode, at = "Joined in the portal", "portal", None
        else:
            how, mode, at = "Absent", "", None
        out.append(
            {
                "person_id": pk,
                "name": names.get(pk, ""),
                "present": bool(mode),
                "how": how,
                "mode": mode,
                "by_phone": mode == "phone",
                "at": at,
            }
        )
    return out


# --- What each audience sees --------------------------------------------------------------------


def _closed_here(meeting, live):
    return (
        BoardDecisionResult.objects.filter(
            decision__meeting=meeting,
            decision__path=DecisionPath.MEETING,
            decision__created_at__gte=live.started_at,
            outcome__in=[DecisionOutcome.ADOPTED, DecisionOutcome.FAILED],
        )
        .select_related("decision", "decision__item", "resolution")
        .order_by("decided_at", "pk")
    )


def _result_row(result, *, names: bool) -> dict:
    decision = result.decision
    row = {
        "title": decision.item.title,
        "motion": decision.text,
        "outcome": result.get_outcome_display(),
        "adopted": result.outcome == DecisionOutcome.ADOPTED,
        "approvals": result.approvals,
        "objections": result.objections,
        "abstentions": result.abstentions,
        "not_voting": result.not_voting,
        "resolution": result.resolution.number if result.resolution_id else "",
        "rows": live_tally(decision).rows if names else [],
        "owner_vote": None,
    }
    # D (owner 2026-12-17): the board sent the question to owners; it was
    # not adopted. "Sent to an owner vote, open until ..." with its link.
    from governance import live_chair

    if live_chair.is_owner_vote_question(decision):
        row["motion"] = live_chair.motion_words(decision)
        work = live_chair.work_for(decision.meeting, decision.item) if decision.meeting_id else None
        vote = work.owner_vote if work is not None and work.owner_vote_id else None
        if result.outcome == DecisionOutcome.ADOPTED:
            row["outcome"] = "Sent to an owner vote"
        else:
            row["outcome"] = "Not sent to an owner vote"
        row["owner_vote"] = (
            {
                "line": live_chair.owner_vote_line(vote),
                "open": vote.status == "open",
                "pk": vote.pk,
            }
            if vote is not None
            else None
        )
    return row


def _withheld_result(result, user) -> bool:
    """A private item's result is withheld from a member whose own matter it
    is (Aikido #12, 0.118 PR comment), as the item itself is, also in the chair
    (owner 2026-12-23); not from the sole board member (D177). An open item's
    result is what every owner reads anyway."""
    item = result.decision.item
    own = agenda.is_own_item(user, item)
    return bool(item.private and own and not sole_board.applies(user))


def _recused_row(result) -> dict:
    return {"title": result.decision.item.title, "recused": True}


def _numbered(meeting, *, board: bool) -> list[dict]:
    """The one agenda (R1): ``agenda.numbered``; owners' numbering leaves
    private items out (they get one line at the end)."""
    return agenda.numbered(meeting, board=board)


def public_view(meeting) -> dict:
    """What owners watching an open meeting see: "Now discussing: item N"
    (or the one executive-session line) and the results of each closed
    vote on a public item. No buttons, no tally while a vote is open."""
    live = live_of(meeting)
    if live is None or _executive_meeting(meeting):
        return {"live": None}
    now_line = ""
    if is_running(live):
        current = live.current_item
        if live.executive or (current is not None and current.private):
            now_line = EXECUTIVE_LINE
        elif current is not None:
            row = next((r for r in _numbered(meeting, board=False) if r["item"] == current), None)
            if row is not None:
                now_line = f"Now discussing: item {row['n']}: {row['title']}"
    results = [
        _result_row(r, names=True)
        for r in _closed_here(meeting, live)
        if not r.decision.item.private
    ]
    return {
        "live": live,
        "running": is_running(live),
        "now_line": now_line,
        "results": results,
    }


def present_view(meeting, user=None) -> dict:
    """The screen-share window: only what owners may see in an open
    meeting (private business as one line), unless the meeting itself is an
    executive session (then the board's view, and an item that is ``user``'s
    own matter shows its title only)."""
    live = live_of(meeting)
    board = _executive_meeting(meeting)
    rows = _numbered(meeting, board=board)
    out = {
        "live": live,
        "running": is_running(live),
        "agenda": rows,
        "executive_line": "" if board else EXECUTIVE_LINE,
        "current_n": None,
        "now_executive": False,
        "motion": "",
        "tally": None,
        "result": None,
        "quorum": quorum(meeting) if live is not None else None,
    }
    if not is_running(live):
        return out
    current = live.current_item
    if not board and (live.executive or (current is not None and current.private)):
        out["now_executive"] = True
        return out
    if current is None:
        return out
    out["current_n"] = next((r["n"] for r in rows if r["item"] == current), None)
    if board and agenda.is_own_item(user, current) and not sole_board.applies(user):
        out["own_current"] = True
        return out
    decision = open_decision(meeting)
    if decision is not None and decision.item_id == current.pk:
        out["motion"] = decision.text
        out["tally"] = live_tally(decision)
        out["quorum"] = quorum(meeting, decision.eligible)
        return out
    out["motion"] = current.motion_text or agenda.draft_motion(current)
    last = (
        _closed_here(meeting, live).filter(decision__item=current).order_by("-decided_at").first()
    )
    if last is not None:
        out["result"] = _result_row(last, names=True)
        out["motion"] = last.decision.text
    return out


def board_view(meeting, user, request) -> dict:
    """The board's live panel (board members and the manager; the manager
    only reads)."""
    live = live_of(meeting)
    me = agenda._person(user)
    serving = agenda.serving_people()
    serving_ids = {p.pk for p in serving}
    out = {
        "live": live,
        "running": is_running(live),
        "can_decide": can(user, "agenda.decide"),
        "serving": me is not None and me.pk in serving_ids,
        "is_chair": live is not None and live.chair_id == getattr(user, "pk", None),
        "agenda": _numbered(meeting, board=True),
        "attendance": attendance(meeting),
        "quorum": quorum(meeting) if live is not None else None,
        "checkin": None,
        "checkin_expires": None,
        "decision": None,
        "tally": None,
        "my_choice": "",
        "recused": False,
        "may_vote": False,
        "phone_people": [],
        "absent_people": [],
        "results": [],
        "chair_name": "",
        "needs_confirm": False,
        "votes_until": votes_until(meeting),
        "board_votes": board_decides(meeting),
        "owners_quorum": None,
    }
    if meeting.kind in OWNER_MEETING_KINDS:
        from governance import elections

        out["owners_quorum"] = elections.quorum_status(meeting)
    # Open page = can vote (owner 2026-12-17): a serving member is covered
    # while their sign-in lasts the meeting; else the page asks them to
    # confirm it's them now, before the meeting starts or as they open it.
    may_vote_here = (
        out["board_votes"]
        and out["serving"]
        and out["can_decide"]
        and meeting.status == MeetingStatus.SCHEDULED
        and (live is None or is_running(live))
    )
    if may_vote_here and is_running(live):
        ensure_checkin(meeting, user, request)
    if may_vote_here and _my_device_checkin(meeting, me, request) is None:
        out["needs_confirm"] = not sign_in_covers(meeting, request)
    if live is None:
        return out
    from core.people import display_name

    out["chair_name"] = display_name(live.chair) or "A board member"
    out["results"] = [
        _recused_row(r) if _withheld_result(r, user) else _result_row(r, names=True)
        for r in _closed_here(meeting, live)
    ]
    checkin = _my_device_checkin(meeting, me, request)
    out["checkin"] = checkin
    # Present by phone is offered to members not yet present (a member the
    # chair added by hand may have no device; one who scanned the QR code
    # has one and votes there).
    from governance import attendance_log

    present = _checkin_ids(meeting) | _qr_ids(meeting) | attendance_log.present_ids(meeting)
    not_present = attendance_log.not_present_ids(meeting)
    present -= not_present
    phone = phone_ids(meeting) - not_present
    names = _names(serving_ids)
    out["phone_people"] = [
        {"pk": pk, "name": names.get(pk, "")} for pk in sorted(phone & serving_ids)
    ]
    out["absent_people"] = [
        {"pk": p.pk, "name": names.get(p.pk, "")}
        for p in serving
        if p.pk not in present
        and p.user_id != getattr(user, "pk", None)
        # Marked "Not present" but on their own device: they vote there.
        and not (p.pk in not_present and _uses_portal(meeting, p, live))
    ]
    decision = open_decision(meeting)
    if decision is not None:
        out["decision"] = decision
        out["tally"] = live_tally(decision)
        out["quorum"] = quorum(meeting, decision.eligible)
        if me is not None:
            out["recused"] = me.pk in decision.excluded
            mine = latest_ballots(decision).get(me.pk)
            out["my_choice"] = CHOICES.get(mine.choice, "") if mine else ""
            out["may_vote"] = (
                out["can_decide"] and me.pk in decision.eligible and checkin is not None
            )
    return out


# The dashboard's "Join live meeting" (owner 2026-12-13): a meeting left
# running by mistake stops showing this long after it started.
DASHBOARD_HOURS = 12


def running_now(now=None) -> bool:
    """Whether any meeting is running live (started, not ended, at most
    ``DASHBOARD_HOURS`` old): yes or no only, for the warning before a restart
    (``core.busy``), whoever asks."""
    now = timezone.now() if now is None else now
    return LiveMeeting.objects.filter(
        ended_at__isnull=True,
        started_at__gte=now - datetime.timedelta(hours=DASHBOARD_HOURS),
        meeting__status=MeetingStatus.SCHEDULED,
    ).exists()


def joinable_now(user, now=None) -> list[dict]:
    """The live meetings ``user`` may join now, for the top of the
    Dashboard: running (started, not ended, at most ``DASHBOARD_HOURS``
    old), scheduled, and visible to them (``Meeting.objects.for_user``:
    owners never see an executive session). The board and the manager
    (``agenda.view``) go to the live screen, everyone else to the meeting's
    page, where owners watch. Presentation only: each page checks again."""
    from django.urls import reverse

    if (
        user is None
        or not getattr(user, "is_authenticated", False)
        or not can(user, "meeting.view")
    ):
        return []
    now = timezone.now() if now is None else now
    visible = Meeting.objects.for_user(user).filter(status=MeetingStatus.SCHEDULED)
    lives = (
        LiveMeeting.objects.filter(
            ended_at__isnull=True,
            started_at__gte=now - datetime.timedelta(hours=DASHBOARD_HOURS),
            meeting__in=visible,
        )
        .select_related("meeting")
        .order_by("started_at", "pk")
    )
    board = can(user, "agenda.view")
    out = []
    for row in lives:
        m = row.meeting
        out.append(
            {
                "meeting": m,
                "started_at": row.started_at,
                "url": reverse("meeting_live" if board else "meeting_detail", args=[m.pk]),
                # Owner 2026-12-16: the portal's join page, never the video link.
                "join_url": reverse("meeting_join", args=[m.pk]) if m.is_online else "",
                "board": board,
            }
        )
    return out


def board_page(meeting, user, request) -> dict:
    """``board_view`` with the chair's and members' 0.90.0 panels."""
    from governance import live_chair

    return live_chair.extend_board(board_view(meeting, user, request), meeting, user, request)


def present_page(meeting, user=None) -> dict:
    from governance import live_chair

    return live_chair.extend_present(present_view(meeting, user), meeting, user)
