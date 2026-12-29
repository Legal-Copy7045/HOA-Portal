"""Elections, proxies, meeting quorum and written consent (Milestone 4).

Elections: owners nominate owners; nominees accept; the board opens voting;
one ballot per lot (by an owner, or by the holder of that lot's proxy for the
meeting), choosing up to the number of open seats; ballots are stored like
secret votes (who voted apart from the unlinked choices). A board member who
is not a candidate (any, when all stand) certifies the count; the elected are proposed for board
seats (with the second approval where it applies). A tie for the last seat is
reported for the board to resolve as the Bylaws say.

Written consent: every board member serving when it is proposed must approve;
one decline means it is not adopted. Counsel should confirm the rule for the
association (Bylaws and the PA nonprofit corporation law).
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.utils import timezone

from audit.services import record_event
from community.models import BoardSeat, Lot, Ownership, Person
from community.rules import rule
from community.services import _refuse_read_only
from core import capacity, policy
from core.policy import can, require, roles_for
from core.scoping import owned_at, system_access
from core.text import single_line
from governance.models import (
    OWNER_MEETING_KINDS,
    Attendance,
    Candidate,
    ConsentRequest,
    ConsentSignature,
    ConsentState,
    Election,
    ElectionChoice,
    ElectionParticipation,
    ElectionResult,
    ElectionState,
    Meeting,
    MeetingStatus,
    Proxy,
    ResolutionKind,
)


class ElectionError(ValueError):
    pass


def _person(actor) -> Person | None:
    """The actor's person, read once per page and login (0.56.0)."""
    from core import request_cache

    def read():
        with system_access("person of actor"):
            return Person.objects.filter(user=actor).first()

    pk = getattr(actor, "pk", None)
    if pk is None:
        return read()
    return request_cache.remember(f"person_of_user:{pk}", read)


CANDIDATE_REFUSAL = (
    "You're a candidate in this election, so another board member needs to open, extend "
    "or close the voting."
)
CERTIFY_REFUSAL = (
    "You're a candidate in this election, so another board member needs to certify the result."
)
NOMINEES_REFUSAL = (
    "You're a candidate in this election, so another board member needs to record the "
    "other nominees' answers or remind them."
)

ADJOURN_REFUSAL = (
    "You're a candidate in this meeting's election, which moves with the meeting, so another "
    "board member needs to record this."
)
WITHDRAW_OTHER_REFUSAL = (
    "You're a candidate in this election, so you can't take another nominee off the ballot. "
    "They can withdraw themselves, or decline the seat after the count."
)


def is_candidate(actor, election: Election) -> bool:
    """Whether ``actor`` stands in ``election``: a live nomination, accepted
    or not yet answered. A nominee who declined or withdrew no longer stands
    (owner, 2026-12-02, D87 addendum), nor one who never answered once voting
    has opened: they are not on the ballot and can no longer decline."""
    if actor is policy.SYSTEM or actor is None:
        return False
    me = _person(actor)
    if me is None:
        return False
    with system_access("candidate check"):
        rows = Candidate.objects.unscoped("is candidate: candidates").filter(
            election_id=election.pk, person=me, withdrawn=False
        )
        if election.state != ElectionState.NOMINATIONS:
            rows = rows.filter(accepted=True)
        return rows.exists()


def whole_board_stands(election: Election) -> bool:
    """Whether every serving board member with a working login has accepted a
    nomination in ``election`` (a small board all standing again), so nobody
    could take its steps (D-ALL-STAND). One who was only named by someone else
    counts as free: they can decline, then take the step."""
    with system_access("whole board stands: board and candidates"):
        serving = list(
            Person.objects.filter(
                pk__in=BoardSeat.objects.active().values_list("person_id", flat=True),
                user__is_active=True,
            ).select_related("user")
        )
        standing = set(
            Candidate.objects.unscoped("whole board stands: candidates")
            .filter(election_id=election.pk, accepted=True, withdrawn=False)
            .values_list("person_id", flat=True)
        )
    able = [p.pk for p in serving if can(p.user, "vote.manage")]
    return bool(able) and standing.issuperset(able)


def must_stand_aside(actor, election: Election) -> bool:
    """A candidate leaves the election's steps to another board member, while
    there is one who doesn't stand (D87, D-ALL-STAND)."""
    return is_candidate(actor, election) and not whole_board_stands(election)


def refuse_candidate(
    actor, election: Election, *, action: str, request=None, error=None, message: str = ""
) -> dict:
    """A candidate does not open, extend, close or certify their own election
    (D87), nor act for the other nominees: another board member does. When
    every board member stands, any of them may: the window rules hold and the
    portal counts (D-ALL-STAND); only withdrawing someone else stays refused.
    Refusals are audited, before any transaction. Returns what the step's own
    audit record adds."""
    if not is_candidate(actor, election):
        return {}
    if whole_board_stands(election):
        if action != "withdraw":
            return {"all_candidates": True}
        message = WITHDRAW_OTHER_REFUSAL
    from core import conflicts

    conflicts.audit_refusal(actor, election, area="election", action=action, request=request)
    raise (error or ElectionError)(message or CANDIDATE_REFUSAL)


def _is_owner(person: Person) -> bool:
    with system_access("is owner"):
        return Ownership.objects.active().filter(person=person).exists()


# --- Elections ----------------------------------------------------------------------------


def create_election(
    *,
    title: str,
    seats: int,
    meeting=None,
    term_years: int = 2,
    citation: str = "",
    nominations_close_at=None,
    actor,
    request=None,
) -> Election:
    require(actor, "vote.manage")
    title = single_line(title)[:200]
    if not title or not 1 <= int(seats) <= 15:
        raise ElectionError("An election needs a title and between 1 and 15 seats.")
    if nominations_close_at is not None:
        _check_nominations_close(nominations_close_at, meeting=meeting)
    election = Election.objects.create(
        title=title,
        seats=int(seats),
        meeting=meeting,
        term_years=max(1, min(int(term_years), 6)),
        citation=single_line(citation)[:200],
        nominations_close_at=nominations_close_at,
        created_by=actor,
    )
    record_event(
        "election.created",
        actor=actor,
        request=request,
        target=election,
        metadata={"seats": election.seats, "close_set": nominations_close_at is not None},
    )
    return election


# --- The meeting moves to another date (D-ELECTION-MOVES) ------------------------------------


def called_off(election: Election) -> bool:
    """Its owners' meeting was canceled and the election waits for the new one.
    One whose count already has its quorum needs no meeting to be certified."""
    if election.state == ElectionState.CERTIFIED or not election.meeting_id:
        return False
    if election.meeting.status != MeetingStatus.CANCELLED:
        return False
    return election.state != ElectionState.CLOSED or not election_quorum(election)["met"]


def voting_or_called_off() -> list[Election]:
    """Elections open for voting, and those not certified whose owners' meeting
    was canceled: one read for My items, which every page counts."""
    from django.db.models import Q

    return list(
        Election.objects.filter(
            Q(state=ElectionState.VOTING)
            | Q(
                state__in=[ElectionState.NOMINATIONS, ElectionState.CLOSED],
                meeting__status=MeetingStatus.CANCELLED,
            )
        ).select_related("meeting")
    )


def new_meeting_choices(election: Election) -> list[Meeting]:
    """The coming owners' meetings the election can move to, soonest first;
    never a meet-the-candidates session."""
    rows = without_candidate_sessions(
        Meeting.objects.filter(
            kind__in=OWNER_MEETING_KINDS,
            status=MeetingStatus.SCHEDULED,
            starts_at__gt=timezone.now(),
        )
    )
    if election.state == ElectionState.NOMINATIONS and election.nominations_close_at:
        rows = rows.filter(starts_at__gt=election.nominations_close_at)
    return list(rows.order_by("starts_at", "pk")[:20])


def without_candidate_sessions(meetings):
    """Leaves out the meet-the-candidates sessions: no business is done there."""
    from governance.models import CandidateSession

    with system_access("candidate sessions"):
        return meetings.exclude(
            pk__in=list(CandidateSession.objects.values_list("meeting_id", flat=True))
        )


def move_to_meeting(election: Election, meeting: Meeting, *, actor, request=None) -> Election:
    """The board holds the election at the new owners' meeting when its own was
    canceled. Nominations, ballots cast and the voting window stay as they
    are; the proxies still in force come along."""
    require(actor, "vote.manage")
    basis = refuse_candidate(
        actor,
        election,
        action="move",
        request=request,
        message="You're a candidate in this election, so another board member needs to move it "
        "to the new meeting.",
    )
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=election.pk)
        # Held, so the new meeting can't be canceled while the election moves to it.
        target = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if locked.state == ElectionState.CERTIFIED:
            raise ElectionError("This election is certified: it stays with its meeting.")
        if not locked.meeting_id or locked.meeting.status != MeetingStatus.CANCELLED:
            raise ElectionError("An election moves only when its own meeting was canceled.")
        if target.pk not in {m.pk for m in new_meeting_choices(locked)}:
            raise ElectionError(
                "Choose a coming owners' meeting (annual or special) that starts after "
                "nominations close."
            )
        _move(locked, target, actor=actor, request=request, basis=basis)
    election.refresh_from_db()
    return election


def elections_adjourned(meeting: Meeting) -> list[Election]:
    """The elections a meeting adjourned for lack of a quorum takes to the next
    one: not certified yet, and without their own quorum (homes that voted
    online count for an election, so it can have one when the meeting has not)."""
    rows = Election.objects.filter(meeting=meeting).exclude(state=ElectionState.CERTIFIED)
    return [e for e in rows.order_by("pk") if not election_quorum(e)["met"]]


def follow_adjournment(meeting: Meeting, to_meeting: Meeting, *, actor, basis, request=None):
    """The adjourned meeting goes on at the next one, with its elections and its
    proxies. Inside the adjournment's transaction."""
    # Held in the order of move_to_meeting.
    list(Election.objects.select_for_update().filter(meeting=meeting).order_by("pk"))
    Meeting.objects.select_for_update().get(pk=to_meeting.pk)
    for election in elections_adjourned(meeting):
        _move(election, to_meeting, actor=actor, request=request, basis=basis.get(election.pk, {}))
    _carry_proxies(meeting, to_meeting)


def _move(election: Election, target: Meeting, *, actor, request, basis: dict) -> None:
    old = election.meeting
    Election.objects.filter(pk=election.pk).update(meeting=target)
    record_event(
        "election.moved",
        actor=actor,
        request=request,
        target=election,
        metadata={
            "from_meeting_id": old.pk,
            "to_meeting_id": target.pk,
            "proxies": _carry_proxies(old, target),
            **basis,
        },
    )


def _carry_proxies(old: Meeting, target: Meeting) -> int:
    """The proxies in force at ``old`` count at ``target`` too, with the day they
    were given; a home that gave (or took back) one for ``target`` keeps that."""
    with system_access("proxies follow the meeting"):
        held = list(Proxy.objects.select_for_update().filter(meeting=old).order_by("pk"))
        taken = set(Proxy.objects.filter(meeting=target).values_list("lot_id", flat=True))
        live = live_proxies(Proxy.objects.filter(pk__in=[p.pk for p in held]))
        rows = [
            Proxy(
                meeting=target,
                lot_id=p.lot_id,
                grantor_id=p.grantor_id,
                holder_id=p.holder_id,
                created_at=p.created_at,
            )
            for p in live
            if p.lot_id not in taken
        ]
        Proxy.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


def _same_proxy(proxy: Proxy):
    """The same proxy at every meeting it was carried to."""
    return Proxy.objects.filter(
        lot_id=proxy.lot_id,
        grantor_id=proxy.grantor_id,
        holder_id=proxy.holder_id,
        created_at=proxy.created_at,
    )


def proxies_carried_from(meeting: Meeting) -> Meeting | None:
    """The earlier meeting whose proxies count at ``meeting`` too, if any."""
    from django.db.models import Exists, OuterRef

    with system_access("proxies carried from"):
        source = (
            Proxy.objects.filter(
                Exists(
                    Proxy.objects.filter(
                        meeting=meeting,
                        revoked_at__isnull=True,
                        lot_id=OuterRef("lot_id"),
                        grantor_id=OuterRef("grantor_id"),
                        holder_id=OuterRef("holder_id"),
                        created_at=OuterRef("created_at"),
                        pk__gt=OuterRef("pk"),  # the copy is the later record
                    )
                )
            )
            .select_related("meeting")
            .order_by("-pk")
            .first()
        )
    return source.meeting if source is not None else None


def proxies_sentence(meeting: Meeting) -> str:
    """For the notice of a meeting that takes over an earlier one's proxies."""
    old = proxies_carried_from(meeting)
    if old is None:
        return ""
    day = timezone.localdate(old.starts_at)
    return (
        f"A proxy given for the {old.title} of {day:%B} {day.day}, {day.year} counts at this "
        "meeting too. An owner can revoke it on this meeting's page in the portal until it is "
        "used."
    )


# --- When nominations close (0.60.0) -------------------------------------------------------


def _check_nominations_close(value, *, meeting=None, now=None) -> None:
    """In the future, and not after the meeting the election is held at."""
    now = now or timezone.now()
    if value <= now:
        raise ElectionError("Nominations must close at a time in the future.")
    if meeting is not None and value >= meeting.starts_at:
        raise ElectionError("Nominations must close before the meeting the election is held at.")


def nominations_open(election: Election, now=None) -> bool:
    """Taking nominations: before the closing time, if one is set. Opening
    voting ends nominations in any case."""
    if election.state != ElectionState.NOMINATIONS:
        return False
    close = election.nominations_close_at
    return close is None or (now or timezone.now()) < close


def extend_nominations(election: Election, *, closes_at, actor, request=None) -> Election:
    """Move the nominations closing time later (never earlier), before voting
    opens; nominees with a live nomination are emailed the new time. A board
    member who stands in the election does not (D87)."""
    require(actor, "vote.manage")
    basis = refuse_candidate(
        actor,
        election,
        action="extend_nominations",
        request=request,
        message="You're a candidate in this election, so another board member needs to "
        "move the nominations deadline.",
    )
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=election.pk)
        if locked.state != ElectionState.NOMINATIONS:
            raise ElectionError("Voting has opened: nominations are closed.")
        old = locked.nominations_close_at
        if old is not None and closes_at <= old:
            raise ElectionError("Nominations can only close later than now set, never earlier.")
        _check_nominations_close(closes_at, meeting=None if called_off(locked) else locked.meeting)
        Election.objects.filter(pk=locked.pk).update(
            nominations_close_at=closes_at, nominations_extended_at=timezone.now()
        )
    election.refresh_from_db()
    told = _email_new_close(election, old=old)
    record_event(
        "election.nominations_extended",
        actor=actor,
        request=request,
        target=election,
        metadata={"nominees_told": told, **basis},
    )
    return election


def _when(value) -> str:
    from governance.window import when

    return when(value)


def nominate(election: Election, *, person: Person, statement: str = "", actor, request=None):
    """Any owner may nominate an owner (themselves included) while nominations
    are open; the board may too."""
    if not (can(actor, "vote.cast") or can(actor, "vote.manage")):
        raise PermissionDenied("nominate")
    if election.state != ElectionState.NOMINATIONS:
        raise ElectionError("Nominations are closed.")
    if not nominations_open(election):
        raise ElectionError(f"Nominations closed on {_when(election.nominations_close_at)}.")
    if not _is_owner(person):
        raise ElectionError("Only current owners can stand for the board.")
    me = _person(actor)
    try:
        candidate = Candidate.objects.unscoped("nominate: candidates").create(
            election=election,
            person=person,
            statement=(statement or "").strip()[:3000],
            nominated_by=actor,
            accepted=me is not None and me.pk == person.pk,  # self-nomination accepts
        )
    except IntegrityError as exc:
        raise ElectionError("That person is already nominated.") from exc
    emailed = False
    if not candidate.accepted:  # nominated by someone else: tell the nominee
        emailed = _email_nominee(candidate)
    record_event(
        "election.nominated",
        actor=actor,
        request=request,
        target=election,
        metadata={"person_id": person.pk, "candidate_id": candidate.pk, "emailed": emailed},
    )
    return candidate


def _acts_for_nominee(actor, candidate: Candidate) -> bool:
    """True when the nominee acts for themselves; False when a board member
    acts for them (a written acceptance, a withdrawal, a reminder). A board
    member who stands in the election takes no such step for anyone else
    (D65, D87): audited and refused. Anyone else is refused (403)."""
    me = _person(actor)
    if me is not None and me.pk == candidate.person_id:
        return True
    if not can(actor, "vote.manage"):
        raise PermissionDenied("nominee")
    return False


def accept_nomination(candidate: Candidate, *, actor, statement: str | None = None, request=None):
    """The nominee accepts (or the board records a written acceptance), only
    while nominations are open: the ballot is fixed when voting opens."""
    basis = {}
    if not _acts_for_nominee(actor, candidate):
        basis = refuse_candidate(
            actor, candidate.election, action="accept", request=request, message=NOMINEES_REFUSAL
        )
    fields = {"accepted": True}
    if statement is not None:
        fields["statement"] = statement.strip()[:3000]
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=candidate.election_id)
        if locked.state != ElectionState.NOMINATIONS:
            raise ElectionError("Nominations are closed: the ballot is fixed.")
        row = (
            Candidate.objects.unscoped("accept nomination: candidates")
            .select_for_update()
            .get(pk=candidate.pk)
        )
        if row.withdrawn:
            raise ElectionError("This nomination was declined or withdrawn.")
        was_accepted = row.accepted
        Candidate.objects.unscoped("accept nomination: candidates").filter(pk=candidate.pk).update(
            **fields
        )
    record_event(
        "election.candidate_accepted",
        actor=actor,
        request=request,
        target=candidate.election,
        metadata={"candidate_id": candidate.pk, **basis},
    )
    candidate.refresh_from_db()
    if not was_accepted:
        _tell_nominator(candidate, ACCEPTED, actor=actor)
    return candidate


def withdraw_candidate(candidate: Candidate, *, actor, request=None):
    """Only while nominations are open: once voting starts the ballot is fixed,
    so no one (not even the board) can drop a candidate and the votes cast for
    them (security review SEC-001). A nominee who has not accepted yet
    declines this way."""
    if not _acts_for_nominee(actor, candidate):
        refuse_candidate(
            actor, candidate.election, action="withdraw", request=request, message=NOMINEES_REFUSAL
        )
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=candidate.election_id)
        if locked.state != ElectionState.NOMINATIONS:
            raise ElectionError(
                "Voting has opened, so the ballot can no longer change. A candidate who "
                "will not serve can decline the seat after the count."
            )
        row = (
            Candidate.objects.unscoped("withdraw candidate: candidates")
            .select_for_update()
            .get(pk=candidate.pk)
        )
        if row.withdrawn:
            return
        Candidate.objects.unscoped("withdraw candidate: candidates").filter(pk=candidate.pk).update(
            withdrawn=True
        )
    outcome = WITHDRAWN if row.accepted else DECLINED
    record_event(
        "election.candidate_withdrawn" if row.accepted else "election.candidate_declined",
        actor=actor,
        request=request,
        target=candidate.election,
        metadata={"candidate_id": candidate.pk},
    )
    candidate.refresh_from_db()
    _tell_nominator(candidate, outcome, actor=actor)


# --- Telling nominees and nominators (0.60.0) ----------------------------------------------
# Personal emails about the person's own nomination, sent at once through the
# normal mail path (comms.notify.send_now: after the commit, test-system
# routing applies). Never an official notice (D44), never a digest; no names
# or addresses in logs or the audit (ids and a yes/no only).

ACCEPTED, DECLINED, WITHDRAWN = "accepted", "declined", "withdrawn"
REMINDER_GAP = datetime.timedelta(days=1)


def _login_email(user_id) -> str:
    """The active login's address, or "" (no login, inactive, no address)."""
    if not user_id:
        return ""
    from accounts.models import User

    with system_access("login email"):
        row = User.objects.filter(pk=user_id, is_active=True).values_list("email", flat=True)
        return (row.first() or "").strip()


def _name_of(user) -> str:
    me = _person(user)
    return me.display_name if me is not None else "A board member"


def _association() -> str:
    from community.models import CommunityProfile

    try:
        return CommunityProfile.get().legal_name or settings.SITE_NAME
    except Exception:  # an email never fails for its branding
        return settings.SITE_NAME


def _election_link(election: Election) -> str:
    from django.urls import reverse

    return settings.PORTAL_BASE_URL + reverse("election_detail", args=[election.pk])


def _nomination_facts(election: Election) -> str:
    lines = [
        f"- Election: {election.title}",
        f"- Seats: {election.seats}",
        f"- Term: {election.term_years} year{'s' if election.term_years != 1 else ''}",
        "- Nominations close: "
        + (
            _when(election.nominations_close_at)
            if election.nominations_close_at
            else "when the board opens voting"
        ),
    ]
    if election.meeting_id and election.meeting.status != MeetingStatus.CANCELLED:
        when = timezone.localtime(election.meeting.starts_at).strftime("%B %-d, %Y")
        lines.append(f"- Meeting: {election.meeting.title}, {when}")
    return "\n".join(lines)


def _email_nominee(candidate: Candidate, *, reminder: bool = False) -> bool:
    """Tell the nominee they were nominated (or remind them). False when they
    have no active login with an address (the board can record a written
    acceptance instead)."""
    from comms.notify import send_now
    from core.site_name import short_name

    with system_access("nominee"):
        person = Person.objects.get(pk=candidate.person_id)
    email = _login_email(person.user_id)
    if not email:
        return False
    election = candidate.election
    association = _association()
    who = _name_of(candidate.nominated_by)
    if reminder:
        subject = f"[{short_name()}] Reminder: please accept or decline your board nomination"
        lead = (
            f"A reminder from the board of {association}: {who} nominated you for the board, "
            "and you have not accepted or declined yet."
        )
    else:
        subject = f"[{short_name()}] You've been nominated for the board of {association}"
        lead = f"{who} has nominated you for the board of {association}."
    note = ""
    if candidate.statement and not candidate.accepted:
        note = f"Their note:\n{candidate.statement}\n\n"
    send_now(
        {email},
        subject=single_line(subject)[:200],
        body=(
            f"Hello {person.display_name},\n\n{lead}\n\n{_nomination_facts(election)}\n\n"
            f"{note}"
            "You will be on the ballot only if you accept before the board opens voting. To "
            "accept (you can add a short statement for owners) or to decline, sign in "
            "and open the election page:\n\n"
            f"{_election_link(election)}\n\n-- \n{settings.SITE_NAME}"
        ),
    )
    return True


def _tell_nominator(candidate: Candidate, outcome: str, *, actor) -> None:
    """Tell whoever nominated someone else that the nominee accepted,
    declined or withdrew. Nobody is told of their own step."""
    from comms.notify import send_now
    from core.site_name import short_name

    nominator_id = candidate.nominated_by_id
    with system_access("nominee"):
        person = Person.objects.get(pk=candidate.person_id)
    if nominator_id in (getattr(actor, "pk", None), person.user_id):
        return
    email = _login_email(nominator_id)
    if not email:
        return
    election = candidate.election
    name = person.display_name
    by_board = person.user_id != getattr(actor, "pk", None)
    if outcome == ACCEPTED:
        subject = f"{name} accepted your nomination"
        text = (
            f"The board recorded {name}'s written acceptance"
            if by_board
            else f"{name} accepted your nomination"
        ) + f" for {election.title}. They will be on the ballot when voting opens."
    elif outcome == DECLINED:
        subject = f"{name} declined your nomination"
        text = (
            f"{name}'s nomination for {election.title} was withdrawn by the board"
            if by_board
            else f"{name} declined your nomination for {election.title}"
        ) + ". They will not be on the ballot."
    else:
        subject = f"{name} withdrew from the election"
        text = (
            f"{name} was withdrawn from {election.title} by the board"
            if by_board
            else f"{name} withdrew from {election.title}"
        ) + ". They will not be on the ballot."
    send_now(
        {email},
        subject=single_line(f"[{short_name()}] {subject}")[:200],
        body=(
            f"{text}\n\nSee the election page (sign in first):\n\n"
            f"{_election_link(election)}\n\n-- \n{settings.SITE_NAME}"
        ),
    )


def _email_new_close(election: Election, *, old) -> int:
    """Tell each nominee with a live nomination the new closing time."""
    from comms.notify import send_now
    from core.site_name import short_name

    with system_access("live nominees"):
        user_ids = list(
            Candidate.objects.unscoped("email new close: candidates")
            .filter(election=election, withdrawn=False)
            .values_list("person__user_id", flat=True)
        )
    told = 0
    for user_id in user_ids:
        email = _login_email(user_id)
        if not email:
            continue
        before = f" (it was {_when(old)})" if old else ""
        send_now(
            {email},
            subject=single_line(
                f"[{short_name()}] Nominations now close {_when(election.nominations_close_at)}"
            )[:200],
            body=(
                f"Nominations for {election.title} now close "
                f"{_when(election.nominations_close_at)}{before}.\n\n"
                "Your nomination stays as it is. You can see the election page here (sign in "
                "first):\n\n"
                f"{_election_link(election)}\n\n-- \n{settings.SITE_NAME}"
            ),
        )
        told += 1
    return told


def can_remind(candidate: Candidate, now=None) -> bool:
    """A reminder at most once a day per nominee, only while they have not
    answered and nominations are open."""
    if candidate.accepted or candidate.withdrawn:
        return False
    if candidate.election.state != ElectionState.NOMINATIONS:
        return False
    now = now or timezone.now()
    return candidate.reminded_at is None or candidate.reminded_at <= now - REMINDER_GAP


def remind_nominee(candidate: Candidate, *, actor, request=None) -> None:
    """The board sends a nominee who has not answered a reminder email (at
    most once a day per nominee; audited by ids). A board member who stands
    in the election does not (D87)."""
    require(actor, "vote.manage")
    basis = refuse_candidate(
        actor, candidate.election, action="remind", request=request, message=NOMINEES_REFUSAL
    )
    me = _person(actor)
    if me is not None and me.pk == candidate.person_id:
        raise ElectionError("Accept or decline your own nomination instead.")
    if candidate.election.state != ElectionState.NOMINATIONS:
        raise ElectionError("Nominations are closed.")
    if candidate.accepted or candidate.withdrawn:
        raise ElectionError("This nominee has already answered.")
    with system_access("nominee"):
        user_id = Person.objects.filter(pk=candidate.person_id).values_list("user_id", flat=True)
        if not _login_email(user_id.first()):
            raise ElectionError(
                "This nominee has no portal login with an email address. Ask them in "
                "person, and record their written acceptance here."
            )
    now = timezone.now()
    from django.db.models import Q

    claimed = (
        Candidate.objects.unscoped("remind nominee: candidates")
        .filter(pk=candidate.pk, accepted=False, withdrawn=False)
        .filter(Q(reminded_at__isnull=True) | Q(reminded_at__lte=now - REMINDER_GAP))
        .update(reminded_at=now)
    )
    if not claimed:
        raise ElectionError("A reminder was sent in the last day. Try again tomorrow.")
    candidate.refresh_from_db()
    _email_nominee(candidate, reminder=True)
    record_event(
        "election.nominee_reminded",
        actor=actor,
        request=request,
        target=candidate.election,
        metadata={"candidate_id": candidate.pk, **basis},
    )


def open_nominations_for(person_id) -> list[Candidate]:
    """This person's nominations still waiting for their answer, while
    nominations are open (My items)."""
    if not person_id:
        return []
    with system_access("my open nominations"):
        return list(
            Candidate.objects.unscoped("open nominations for: candidates")
            .filter(
                person_id=person_id,
                accepted=False,
                withdrawn=False,
                election__state=ElectionState.NOMINATIONS,
            )
            .select_related("election")
            .order_by("created_at", "pk")
        )


def unaccepted_count(election: Election) -> int:
    with system_access("unaccepted nominees"):
        return (
            Candidate.objects.unscoped("unaccepted count: candidates")
            .filter(election=election, accepted=False, withdrawn=False)
            .count()
        )


def ballot_candidates(election: Election):
    return (
        Candidate.objects.unscoped("ballot candidates: candidates")
        .filter(election=election, accepted=True, withdrawn=False)
        .select_related("person")
    )


def open_voting(
    election: Election, *, opens_at=None, closes_at=None, actor, request=None
) -> Election:
    """Close nominations and open voting for a window: an opening time (now
    or later) and a closing time at least ``vote.min_open_days`` after it
    (D61). Voting closes by itself at the closing time."""
    from governance import window

    require(actor, "vote.manage")
    basis = refuse_candidate(actor, election, action="open", request=request)
    if election.state != ElectionState.NOMINATIONS:
        raise ElectionError("Voting can only be opened once, after nominations.")
    if election.nominations_close_at is not None and nominations_open(election):
        raise ElectionError(
            f"Nominations are open until {_when(election.nominations_close_at)}. "
            "Open voting after they close."
        )
    if not ballot_candidates(election).exists():
        raise ElectionError("No candidate has accepted a nomination yet.")
    now = timezone.now()
    try:
        start = window.check_window(opens_at, closes_at, now=now)
    except window.WindowError as exc:
        raise ElectionError(str(exc)) from exc
    from community import owned_homes

    # D175: homes with no owner are not counted, fixed when voting opens.
    eligible = owned_homes.counted_homes()
    quorum = _quorum_percent()  # fixed too, like a formal vote's (§ 5309(a)(1))
    from governance import ballot_links, statute_rules, vote_documents

    # Together: an election never opens without the documents it lists.
    with vote_documents.opened_whole(election):
        Election.objects.select_for_update().filter(pk=election.pk).exists()
        if not ballot_candidates(election).exists():  # the last one may have withdrawn
            raise ElectionError("No candidate has accepted a nomination yet.")
        try:  # § 5308(d): a requested pre-election session comes 7 days first
            statute_rules.check_before_voting(election, start)
        except statute_rules.StatuteError as exc:
            raise ElectionError(str(exc)) from exc
        opened = Election.objects.filter(pk=election.pk, state=ElectionState.NOMINATIONS).update(
            state=ElectionState.VOTING,
            eligible_lots=eligible,
            homes_not_counted=owned_homes.uncounted_homes(),
            quorum_percent=quorum,
            voting_opens_at=start,
            voting_closes_at=closes_at,
        )
        if not opened:
            raise ElectionError("Voting can only be opened once, after nominations.")
        record_event(
            "election.voting_opened",
            actor=actor,
            request=request,
            target=election,
            metadata={"open_days": (closes_at - start).days, **basis},
        )
        election.refresh_from_db()
        try:
            vote_documents.freeze(election)  # D120: what voters see is fixed now
        except vote_documents.VoteDocumentError as exc:
            raise ElectionError(str(exc)) from exc
    ballot_links.issue(election)  # personal, single-use, signed-in links (D24)
    from governance import paper_voting

    paper_voting.prepare(election, actor=actor)  # homes no ballot email reaches (0.60.0)
    return election


def close_voting(
    election: Election, *, actor, reason: str = "", at_deadline: bool = False, request=None
) -> Election:
    """Close voting. SYSTEM closes at the deadline (the periodic task, D61);
    the board closes before the deadline only when the rule
    ``vote.allow_early_close`` is on, with a reason."""
    from governance import window

    basis = {}
    if actor is not policy.SYSTEM:
        require(actor, "vote.manage")
        basis = refuse_candidate(actor, election, action="close", request=request)
        at_deadline = False
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=election.pk)
        if locked.state != ElectionState.VOTING:
            raise ElectionError("Voting is not open.")
        if at_deadline:
            how = "deadline"
            if not window.past_deadline(locked):
                raise ElectionError("The deadline has not passed.")
        elif actor is policy.SYSTEM:
            how = "system"
        else:
            try:
                how = window.require_early_close(locked, reason)
            except window.WindowError as exc:
                raise ElectionError(str(exc)) from exc
        Election.objects.filter(pk=election.pk).update(
            state=ElectionState.CLOSED,
            voting_closed_at=timezone.now(),
            closed_at_deadline=how == "deadline",
            early_close_reason=window.clean_reason(reason) if how == "early" else "",
        )
        # Every pooled ballot is written before the count (D56).
        from governance import mixing

        mixing.flush(mixing.ELECTION, locked.pk, final=True)
    record_event(
        "election.voting_closed",
        actor=None if actor is policy.SYSTEM else actor,
        request=request,
        target=election,
        metadata={"how": how, **basis},
    )
    election.refresh_from_db()
    return election


def lots_actor_may_vote_for(election: Election, actor) -> list[dict]:
    """Lots this person can still cast an election ballot for: their own, and
    lots whose live proxy for the election's meeting names them."""
    from governance import window

    if not window.casting_open(election):
        return []
    roles = policy.roles_for(actor)
    out = {}
    if can(actor, "vote.cast"):
        for lot_id in roles.owned_lot_ids:
            out[lot_id] = False
    if election.meeting_id and roles.person_id:
        with system_access("proxy lots"):
            for lot_id in live_proxies(
                Proxy.objects.filter(meeting_id=election.meeting_id, holder_id=roles.person_id)
            ).values_list("lot_id", flat=True):
                out.setdefault(lot_id, True)
    with system_access("voted lots"):
        voted = set(
            ElectionParticipation.objects.unscoped("lots actor may vote for: election turnout")
            .filter(election=election)
            .values_list("lot_id", flat=True)
        )
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=list(out))}
    return [
        {"lot": lots[lot_id], "by_proxy": by_proxy}
        for lot_id, by_proxy in sorted(out.items())
        if lot_id not in voted and lot_id in lots
    ]


def my_lots_participation(election: Election, user) -> tuple[list, list]:
    """Ballots cast for the lots this person owns, as (mine, earlier): mine
    were cast since they own the lot; earlier ones before they owned it (the
    seller's). Only that a ballot was cast, never its choices (D21). A buyer
    is never told the seller's ballot was theirs (reviews BUG-004, R2-010)."""
    roles = policy.roles_for(user)
    if not roles.owned_lot_ids:
        return [], []
    since = dict(roles.owned_since)
    mine, earlier = [], []
    with system_access("my lots' election participation"):
        rows = (
            ElectionParticipation.objects.unscoped("my lots participation: election turnout")
            .filter(election=election, lot_id__in=roles.owned_lot_ids)
            .select_related("lot")
            .order_by("lot__number")
        )
        for row in rows:
            # From the moment the sale was recorded, also one recorded late.
            ours = row.lot_id in since and owned_at(roles, row.lot_id, row.cast_at)
            (mine if ours else earlier).append(row)
    return mine, earlier


def cast_election_ballot(
    election: Election, *, lot_id: int, candidate_ids: list[int], actor, request=None
) -> None:
    try:
        candidate_ids = list(dict.fromkeys(int(c) for c in candidate_ids))
        lot_id = int(lot_id)
    except (TypeError, ValueError) as exc:
        raise ElectionError("Choose from the candidates on the ballot.") from exc
    _refuse_read_only(actor)  # a former owner's login changes nothing (BUG-002)
    _refuse_if_locked(actor, "election ballot")
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=election.pk)
        if locked.state != ElectionState.VOTING:
            raise ElectionError("Voting is not open.")
        from governance import window

        if not window.casting_open(locked):
            raise ElectionError("Voting is not open at this time (see the voting window).")
        allowed = {row["lot"].pk: row["by_proxy"] for row in lots_actor_may_vote_for(locked, actor)}
        if lot_id not in allowed:
            raise ElectionError("You cannot cast a ballot for that home (or it has voted).")
        if not candidate_ids or len(candidate_ids) > locked.seats:
            raise ElectionError(f"Choose between 1 and {locked.seats} candidates.")
        valid = set(ballot_candidates(locked).values_list("pk", flat=True))
        if not set(candidate_ids) <= valid:
            raise ElectionError("Choose from the candidates on the ballot.")
        if allowed[lot_id]:
            from governance.services import GovernanceError, _hold_proxy

            try:
                _hold_proxy(locked.meeting_id, lot_id, roles_for(actor).person_id)
            except GovernanceError as exc:
                raise ElectionError(str(exc)) from exc
        try:
            with transaction.atomic():
                ElectionParticipation.objects.unscoped(
                    "cast election ballot: election turnout"
                ).create(election=locked, lot_id=lot_id, cast_by=actor, by_proxy=allowed[lot_id])
        except IntegrityError as exc:
            raise ElectionError("A ballot was already cast for this home.") from exc
        # Into the mixing pool, unlinked from the participation row; written
        # to ElectionChoice later, shuffled, in another transaction (D56).
        from governance import mixing

        mixing.pool_election_ballot(locked, candidate_ids)
    record_event(
        "election.ballot_cast",
        actor=actor,
        request=request,
        target=election,
        metadata={"lot_id": lot_id, "by_proxy": allowed[lot_id]},
    )
    from governance.services import tell_co_owners

    tell_co_owners(election, lot_id=lot_id, actor=actor, by_proxy=allowed[lot_id])


def tally(election: Election) -> dict:
    """Votes per candidate. Once voting has closed anything still in the
    mixing pool is written first (D56); while voting is open ``pending``
    says how many ballots are not yet in the counts. Without a quorum
    (``quorum``) nobody is elected (68 Pa.C.S. § 5309(a)(1))."""
    from governance import mixing

    mixing.settle_if_final(mixing.ELECTION, election)
    pending = mixing.pending_count(mixing.ELECTION, election.pk)
    counts = dict(
        ElectionChoice.objects.filter(election=election)
        .values_list("candidate")
        .annotate(n=Count("pk"))
        .values_list("candidate", "n")
    )
    rows = sorted(
        ({"candidate": c, "votes": counts.get(c.pk, 0)} for c in ballot_candidates(election)),
        key=lambda r: (-r["votes"], r["candidate"].person.display_name),
    )
    seats = election.seats
    cutoff = rows[seats - 1]["votes"] if len(rows) >= seats else None
    beyond = rows[seats]["votes"] if len(rows) > seats else None
    tie_for_last = cutoff is not None and beyond is not None and cutoff == beyond and cutoff > 0
    quorum = election_quorum(election)
    for i, r in enumerate(rows):
        r["elected"] = (
            quorum["met"]
            and i < seats
            and r["votes"] > 0
            and not (tie_for_last and r["votes"] == cutoff)
        )
        r["tied"] = tie_for_last and r["votes"] == cutoff
    with system_access("turnout"):
        ballots = (
            ElectionParticipation.objects.unscoped("tally: election turnout")
            .filter(election=election)
            .count()
        )
    return {
        "rows": rows,
        "ballots": ballots,
        "homes": homes_counted(election),
        "tie_for_last": tie_for_last,
        "pending": pending,
        "quorum": quorum,
    }


def _quorum_percent() -> int:
    """The quorum rule (Bylaws), else the Act's 20% (68 Pa.C.S. § 5309(a)(1))."""
    return int(rule("vote.quorum_percent") or 20)


def _homes_counted_at(election: Election):
    """When the homes were counted: at Open voting, which can come before a
    voting window that starts later (#765)."""
    from audit.models import AuditEvent

    starts = election.voting_opens_at
    if not election.homes_not_counted:
        return starts
    pressed = (
        AuditEvent.objects.filter(
            action="election.voting_opened",
            target_type="governance.election",
            target_id=str(election.pk),
        )
        .order_by("occurred_at")
        .values_list("occurred_at", flat=True)
        .first()
    )
    return min(t for t in (starts, pressed) if t) if starts or pressed else None


def _late_homes(election: Election, homes: set[int]) -> int:
    from governance.services import late_homes

    if not homes or not election.homes_not_counted:
        return 0
    return late_homes(homes, _homes_counted_at(election), election.homes_not_counted)


def homes_counted(election: Election) -> int:
    """The homes its ballots are measured against: those with an owner when voting opened,
    and any home that got its first owner since and voted (as for a formal vote)."""
    base = election.eligible_lots or 0
    if not base or not election.homes_not_counted:
        return base
    with system_access("homes counted: election turnout"):
        voted = set(
            ElectionParticipation.objects.unscoped("homes counted: election turnout")
            .filter(election=election)
            .values_list("lot_id", flat=True)
        )
    return base + _late_homes(election, voted)


def election_quorum(election: Election) -> dict:
    """Whether enough homes took part to elect: those that cast a ballot and
    those represented at the election's meeting, each home once, against the
    homes counted and the quorum fixed when voting opened. After two meetings
    without a quorum, those who attend are one for electing directors
    (15 Pa.C.S. § 5756(b)(1), by 68 Pa.C.S. § 5309(a)(2)). ``waiting``: its
    meeting is not marked held, so more homes may still count: at the new
    meeting when it was canceled (D-ELECTION-MOVES)."""
    if election.quorum_met is not None:  # certified: as it was then
        return {"met": election.quorum_met, "waiting": False}
    meeting = election.meeting
    with system_access("election quorum"):
        homes = set(
            ElectionParticipation.objects.unscoped("election quorum: election turnout")
            .filter(election=election)
            .values_list("lot_id", flat=True)
        )
        if meeting is not None:
            in_person, by_proxy = _represented_lots(meeting)
            homes |= in_person | by_proxy
    percent = election.quorum_percent or _quorum_percent()
    # A home that got its first owner since voting opened counts on both sides.
    eligible = (election.eligible_lots or 0) + _late_homes(election, homes)
    needed = -(-eligible * percent // 100)
    # Those who attend are a quorum only once the meeting was held.
    held = meeting is not None and meeting.status == MeetingStatus.HELD
    fallback = held and _quorum_fallback(meeting)["elect"]
    met = bool(eligible and homes and (len(homes) >= needed or fallback))
    return {
        "met": met,
        "homes": len(homes),
        "needed": needed,
        "eligible": eligible,
        "percent": percent,
        "waiting": not met and meeting is not None and not held,
    }


def _add_years(day: datetime.date, years: int) -> datetime.date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February into a non-leap year
        return day.replace(year=day.year + years, day=28)


def certify(election: Election, *, actor, request=None) -> dict:
    """A board member who is not a candidate certifies the count (any of them
    when the whole board stands, D-ALL-STAND); results are
    recorded permanently and the elected are proposed for board seats.
    Without a quorum nobody is elected, and it waits for the election's
    meeting, where more homes may be represented."""
    require(actor, "vote.manage")
    basis = refuse_candidate(
        actor, election, action="certify", request=request, message=CERTIFY_REFUSAL
    )
    with transaction.atomic():
        locked = Election.objects.select_for_update().get(pk=election.pk)
        if locked.state != ElectionState.CLOSED:
            raise ElectionError("Close voting before certifying.")
        result = tally(locked)
        if result["quorum"]["waiting"] and called_off(locked):
            raise ElectionError(
                "There is no quorum yet, and the meeting was canceled. Move the election to the "
                "new owners' meeting first: homes represented there count toward it."
            )
        if result["quorum"]["waiting"]:
            raise ElectionError(
                "There is no quorum yet. Homes represented at the meeting count toward it: "
                "certify after the meeting, once everyone there is checked in and the meeting is "
                "marked held."
            )
        for r in result["rows"]:
            ElectionResult.objects.create(
                election=locked, candidate=r["candidate"], votes=r["votes"], elected=r["elected"]
            )
        Election.objects.filter(pk=locked.pk).update(
            state=ElectionState.CERTIFIED,
            certified_by=actor,
            certified_at=timezone.now(),
            quorum_met=result["quorum"]["met"],
        )
    record_event(
        "election.certified",
        actor=actor,
        request=request,
        target=election,
        metadata={
            "ballots": result["ballots"],
            "tie": result["tie_for_last"],
            "quorum": result["quorum"]["met"],
            **basis,
        },
    )
    from community.services import CommunityError, propose_board_seat

    today = timezone.localdate()
    me = _person(actor)
    # The certifier's own seat last: it always waits for another board member,
    # who may be one of the others just seated.
    for r in sorted(
        result["rows"], key=lambda r: me is not None and r["candidate"].person_id == me.pk
    ):
        if r["elected"]:
            person = r["candidate"].person
            with system_access("election: the elected person's record"):
                person.refresh_from_db(fields=["merged_into"])
                person = person.merged_into or person  # merged a moment ago (D-MERGE-ELECTION)
            try:
                propose_board_seat(
                    person=person,
                    seat_type="owner_elected",
                    term_start=today,
                    term_end=_add_years(today, election.term_years) - datetime.timedelta(days=1),
                    citation=f"Elected: {election.title}"
                    + (f" ({election.citation})" if election.citation else ""),
                    actor=actor,
                    request=request,
                    elected=True,
                )
            except CommunityError:
                continue  # e.g. already holds a seat; the board handles it
    return result


# --- Proxies ------------------------------------------------------------------------------


def _refuse_if_locked(actor, what: str) -> None:
    """D58: no ballots or proxies for a while after a self-service recovery."""
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(actor, what, ElectionError)


def grant_proxy(meeting: Meeting, *, lot: Lot, holder: Person, actor, request=None) -> Proxy:
    require(actor, "vote.cast")
    _refuse_if_locked(actor, "proxy")
    roles = policy.roles_for(actor)
    if lot.pk not in roles.owned_lot_ids:
        raise PermissionDenied("proxy")
    if meeting.kind not in OWNER_MEETING_KINDS:
        # Owners vote only at owners' meetings; a proxy for a board meeting
        # would look valid but have no effect (WT-002).
        raise ElectionError(
            "Proxies are only for owners' meetings. Owners may attend a board "
            "meeting and speak, but they do not vote there."
        )
    if meeting.starts_at < timezone.now() - datetime.timedelta(hours=12):
        raise ElectionError("That meeting has already taken place.")
    grantor = _person(actor)
    if grantor is None or holder.pk == grantor.pk:
        raise ElectionError("Choose someone else to hold your proxy.")
    with transaction.atomic(), system_access("grant proxy"):
        # One at a time with an election and its proxies moving to this meeting.
        Meeting.objects.select_for_update().get(pk=meeting.pk)
        Proxy.objects.filter(meeting=meeting, lot=lot, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        proxy = Proxy.objects.create(meeting=meeting, lot=lot, grantor=grantor, holder=holder)
    record_event(
        "meeting.proxy_granted",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"lot_id": lot.pk},
    )
    return proxy


def holds_proxy(person_id: int) -> bool:
    """Whether this person holds a live proxy for a meeting still scheduled."""
    with system_access("my items: proxies held"):
        return live_proxies(
            Proxy.objects.filter(holder_id=person_id, meeting__status=MeetingStatus.SCHEDULED)
        ).exists()


def live_proxies(queryset, on=None):
    """Proxies not revoked whose grantor still owns the lot: a sale ends the
    seller's proxy (security review SEC-003). The holder must also still be
    able to act: an owner of some lot, or on the board. A holder who has sold
    (a read-only former owner) can no longer use it (review BUG-002)."""
    from django.db.models import Exists, OuterRef

    owns = Ownership.objects.active(on).filter(
        person_id=OuterRef("grantor_id"), lot_id=OuterRef("lot_id")
    )
    holder_owns = Ownership.objects.active(on).filter(person_id=OuterRef("holder_id"))
    holder_seat = BoardSeat.objects.active(on).filter(person_id=OuterRef("holder_id"))
    return (
        queryset.filter(revoked_at__isnull=True)
        .filter(Exists(owns))
        .filter(Exists(holder_owns) | Exists(holder_seat))
    )


def revoke_proxy(proxy: Proxy, *, actor, request=None) -> None:
    """The home's owners only: the board and the manager never end another
    home's vote (#765)."""
    if proxy.lot_id not in policy.roles_for(actor).owned_lot_ids:
        raise PermissionDenied("proxy")
    _refuse_if_locked(actor, "proxy")
    with transaction.atomic(), system_access("revoke proxy"):
        # Held first: a move copying this home's proxy at this moment is waited for.
        Proxy.objects.select_for_update().get(pk=proxy.pk)
        _same_proxy(proxy).filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
    record_event(
        "meeting.proxy_revoked",
        actor=actor,
        request=request,
        target=proxy.meeting,
        metadata={"lot_id": proxy.lot_id},
    )


def _represented_lots(meeting: Meeting) -> tuple[set[int], set[int]]:
    """(homes with an owner present, further homes whose proxy holder is
    present) at the meeting, by the ownership on its date."""
    with system_access("quorum"):
        present = set(
            Attendance.objects.unscoped("quorum status: attendance")
            .filter(meeting=meeting, present=True)
            .values_list("person_id", flat=True)
        )
        # QR check-in (0.90.0, D196): owners who checked in are present.
        from governance.checkin import arrived_person_ids

        present |= arrived_person_ids(meeting)
        # Owner 2026-12-16: presence by any route counts (the meeting page
        # open while live, the portal's join link), even after leaving.
        from governance import attendance_log

        present |= attendance_log.present_ids(meeting)
        on = timezone.localtime(meeting.starts_at).date()
        lots = set(
            Ownership.objects.active(on)
            .filter(person_id__in=present)
            .values_list("lot_id", flat=True)
        )
        by_proxy = (
            set(
                live_proxies(
                    Proxy.objects.filter(meeting=meeting, holder_id__in=present), on
                ).values_list("lot_id", flat=True)
            )
            - lots
        )
    return lots, by_proxy


def quorum_status(meeting: Meeting) -> dict:
    """Lots represented (an owner present, or a proxy whose holder is present)
    against the quorum rule (Bylaws, else the Act's 20%)."""
    from community import owned_homes

    lots, by_proxy = _represented_lots(meeting)
    # D175: homes with no owner on the meeting's date are not counted
    # (the same date the attendance and proxies are counted on).
    on = timezone.localtime(meeting.starts_at).date()
    eligible = owned_homes.counted_homes(on)
    not_counted = owned_homes.uncounted_homes(on)
    percent = _quorum_percent()
    needed = -(-eligible * int(percent) // 100)  # ceiling
    represented = len(lots) + len(by_proxy)
    return {
        "eligible": eligible,
        "in_person": len(lots),
        "by_proxy": len(by_proxy),
        "represented": represented,
        "percent": percent,
        "needed": needed,
        "met": eligible > 0 and represented >= needed,
        "not_counted": not_counted,
        # § 5309(a)(2): after two meetings without a quorum, 15 Pa.C.S.
        # § 5756(b) may make those who attend a quorum (shown, never assumed).
        "fallback": _quorum_fallback(meeting),
    }


def _quorum_fallback(meeting: Meeting) -> dict:
    from governance import statute_rules

    return statute_rules.fallback(meeting)


# --- Written consent ------------------------------------------------------------------------


def propose_consent(*, title: str, text: str, citation: str = "", actor, request=None):
    require(actor, "resolution.record")
    title = single_line(title)[:200]
    if not title or not (text or "").strip():
        raise ElectionError("A resolution needs a title and its text.")
    with transaction.atomic(), system_access("consent signers"):
        consent = ConsentRequest.objects.unscoped("propose consent: written consents").create(
            title=title, text=text.strip(), citation=single_line(citation)[:200], created_by=actor
        )
        consent.signers.set(
            Person.objects.filter(
                pk__in=BoardSeat.objects.active().values_list("person_id", flat=True)
            )
        )
        signer_count = consent.signers.count()
    record_event(
        "consent.proposed",
        actor=actor,
        request=request,
        target=consent,
        metadata={"signers": signer_count},
    )
    return consent


def sign_consent(consent: ConsentRequest, *, approve: bool, actor, request=None):
    require(actor, "resolution.record")
    me = _person(actor)
    with transaction.atomic(), system_access("consent signers"):
        locked = (
            ConsentRequest.objects.unscoped("sign consent: written consents")
            .select_for_update()
            .get(pk=consent.pk)
        )
        if locked.state != ConsentState.OPEN:
            raise ElectionError("This consent is no longer open.")
        if me is None or not locked.signers.filter(pk=me.pk).exists():
            raise ElectionError("Only the board members asked can sign.")
        try:
            with transaction.atomic():
                signed_as = capacity.board_member(me) or capacity.director()
                ConsentSignature.objects.unscoped("sign consent: consent signatures").create(
                    consent=locked,
                    person=me,
                    signed_by=actor,
                    approve=approve,
                    **signed_as.fields(),
                )
        except IntegrityError as exc:
            raise ElectionError("You have already signed.") from exc
        if not approve:
            ConsentRequest.objects.unscoped("sign consent: written consents").filter(
                pk=locked.pk
            ).update(state=ConsentState.FAILED)
        elif (
            locked.signatures.unscoped("consent count").filter(approve=True).count()
            == locked.signers.count()
        ):
            from governance.services import record_resolution

            resolution = record_resolution(
                kind=ResolutionKind.RESOLUTION,
                title=locked.title,
                text=locked.text,
                adopted_on=timezone.localdate(),
                votes_for=locked.signers.count(),
                citation=(
                    "Unanimous written consent of the board"
                    + (f" ({locked.citation})" if locked.citation else "")
                ),
                actor=actor,
                request=request,
            )
            ConsentRequest.objects.unscoped("sign consent: written consents").filter(
                pk=locked.pk
            ).update(state=ConsentState.ADOPTED, resolution=resolution)
    record_event(
        "consent.signed",
        actor=actor,
        request=request,
        target=consent,
        metadata={"approve": approve},
    )
    consent.refresh_from_db()
    return consent


def withdraw_consent(consent: ConsentRequest, *, actor, request=None) -> None:
    """Any board member may withdraw an open consent (e.g. a signer left the
    board, so it can never become unanimous)."""
    require(actor, "resolution.record")
    updated = (
        ConsentRequest.objects.unscoped("withdraw consent: written consents")
        .filter(pk=consent.pk, state=ConsentState.OPEN)
        .update(state=ConsentState.WITHDRAWN)
    )
    if updated:
        record_event("consent.withdrawn", actor=actor, request=request, target=consent)


def consents_awaiting(user) -> list:
    """Open written consents this board member has not answered yet (My
    items). Empty for anyone who cannot sign."""
    if not can(user, "resolution.record"):
        return []
    me = _person(user)
    if me is None:
        return []
    from governance.models import ConsentRequest, ConsentState

    with system_access("consents awaiting a signer"):
        return list(
            ConsentRequest.objects.unscoped("consents awaiting: written consents")
            .filter(state=ConsentState.OPEN, signers=me)
            .exclude(signatures__person=me)
            .order_by("created_at", "pk")
        )
