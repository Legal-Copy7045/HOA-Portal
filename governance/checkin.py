"""QR check-in at a meeting (owner 2026-12-10, D196).

The screen-share window shows one QR code for the whole meeting. The code
changes every minute: it is an HMAC of the meeting and the minute under a
random key kept per meeting (``MeetingQR.key``, 256 bits), so it cannot be
guessed, belongs to that meeting only and is refused once the meeting has
ended. Scanning it opens the "I'm here" page, which like every page needs a
signed-in person (no anonymous page, D79); "I'm here" records the person's
name and arrival time once (``MeetingArrival``, append-only). Anyone
attending may check in, in person or remotely, so a code a few minutes old
still works (``VALID_MINUTES``: signing in can take a while).

* Board and owners' meetings: always on. Arrivals are listed as Present in
  the official minutes, and an owners' meeting counts the homes of owners
  who arrived towards its quorum (``governance.elections.quorum_status``).
* Committee meetings: optional; the chair of the meeting's committee
  (``Meeting.committee``) turns the code on (``set_committee_code``); a
  simple attendance list.
* "Not present" (E-3, owner 2026-12-10: check-ins count toward quorum): the
  person running the meeting reverses a check-in of someone who is not
  there, with a reason (``MeetingArrivalReversal``, append-only). Quorum,
  the list and the minutes leave reversed arrivals out. Not an elevation
  (core.approval_rules): the chair's ordinary duty, like adding a walk-in.
* Executive sessions: none (board only; members check in with "I'm here"
  on the live page).

The board member running the meeting (the live meeting's chair, else any
serving board member; a committee meeting: its chair) adds a walk-in by
hand, recorded as added by them. Audit: ids only.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from community.models import Person
from core import locks
from core.policy import can, require
from core.scoping import system_access
from core.text import single_line
from governance.models import (
    ArrivalHow,
    CommitteeMembership,
    CommitteeRole,
    LiveMeeting,
    Meeting,
    MeetingArrival,
    MeetingArrivalReversal,
    MeetingKind,
    MeetingQR,
    MeetingStatus,
)

# How long a code stays good after its minute (it changes every minute on
# the screen; signing in first can take a few).
VALID_MINUTES = 10
OPENS_EARLY_MINUTES = 30
# A meeting with no end time is open for check-in this long after it starts
# when nobody marks it held (an owners' meeting has no live page to end).
LATE_HOURS = 4
ALWAYS_ON = (MeetingKind.BOARD, MeetingKind.ANNUAL, MeetingKind.SPECIAL)


class CheckInError(ValueError):
    pass


# --- The code ----------------------------------------------------------------------------------


def code_record(meeting) -> MeetingQR:
    """The meeting's code record (made on first use with a fresh key)."""
    qr = MeetingQR.objects.filter(meeting=meeting).first()
    if qr is not None:
        return qr
    try:
        with transaction.atomic():
            return MeetingQR.objects.create(
                meeting=meeting,
                key=secrets.token_hex(32),
                enabled=meeting.kind in ALWAYS_ON,
            )
    except IntegrityError:
        return MeetingQR.objects.get(meeting=meeting)


def applies(meeting) -> bool:
    """Whether the meeting has a check-in code at all: board and owners'
    meetings always; a committee meeting once its chair turned it on."""
    if meeting.kind in ALWAYS_ON:
        return True
    if meeting.kind == MeetingKind.COMMITTEE:
        qr = MeetingQR.objects.filter(meeting=meeting).first()
        return bool(qr and qr.enabled)
    return False


def ended(meeting, now=None) -> bool:
    """The meeting is over: canceled or marked held, its live page ended, or
    (no end recorded) hours past its time."""
    now = now or timezone.now()
    if meeting.status != MeetingStatus.SCHEDULED:
        return True
    live = LiveMeeting.objects.filter(meeting=meeting).first()
    if live is not None and live.ended_at is not None:
        return True
    return now > meeting.ends_at_or_default + datetime.timedelta(hours=LATE_HOURS)


def is_open(meeting, now=None) -> bool:
    now = now or timezone.now()
    return (
        applies(meeting)
        and not ended(meeting, now)
        and now >= meeting.starts_at - datetime.timedelta(minutes=OPENS_EARLY_MINUTES)
    )


def _minute(now) -> int:
    return int(now.timestamp() // 60)


def _mac(qr: MeetingQR, meeting_id: int, minute: int) -> str:
    message = f"meeting-checkin:{meeting_id}:{minute}".encode()
    return hmac.new(bytes.fromhex(qr.key), message, hashlib.sha256).hexdigest()[:40]


def current_code(meeting, now=None) -> str:
    """The code for this minute: "<minute>.<mac>"."""
    now = now or timezone.now()
    minute = _minute(now)
    return f"{minute}.{_mac(code_record(meeting), meeting.pk, minute)}"


def code_ok(meeting, code: str, now=None) -> bool:
    """A code this meeting showed in the last ``VALID_MINUTES`` minutes."""
    now = now or timezone.now()
    try:
        minute_text, mac = (code or "").split(".", 1)
        minute = int(minute_text)
    except ValueError:
        return False
    current = _minute(now)
    if not current - VALID_MINUTES <= minute <= current:
        return False
    qr = MeetingQR.objects.filter(meeting=meeting).first()
    if qr is None:
        return False
    return hmac.compare_digest(_mac(qr, meeting.pk, minute), mac)


# --- Who runs it -------------------------------------------------------------------------------


def _person(actor) -> Person | None:
    from governance import agenda

    return agenda._person(actor)


def committee_chaired(actor, committee_id=None) -> list:
    """The committees ``actor`` chairs now."""
    me = _person(actor)
    if me is None:
        return []
    with system_access("check-in: committees chaired"):
        rows = CommitteeMembership.objects.active().filter(
            person=me, role=CommitteeRole.CHAIR, committee__active=True
        )
        if committee_id is not None:
            rows = rows.filter(committee_id=committee_id)
        return [m.committee for m in rows.select_related("committee")]


def runs(actor, meeting) -> bool:
    """Who may add a walk-in and see the full arrivals list: a committee
    meeting's chair (of the committee that turned its code on); for a board
    meeting being run live, its chair; otherwise any serving board member."""
    if meeting.kind == MeetingKind.COMMITTEE:
        qr = MeetingQR.objects.filter(meeting=meeting).first()
        return bool(qr and qr.committee_id and committee_chaired(actor, qr.committee_id))
    if not can(actor, "meeting.walk_in"):
        return False
    from governance import agenda

    me = _person(actor)
    if me is None or me.pk not in {p.pk for p in agenda.serving_people()}:
        return False
    live = LiveMeeting.objects.filter(meeting=meeting, ended_at__isnull=True).first()
    if live is not None:
        return live.chair_id == actor.pk
    return True


def may_show(user, meeting) -> bool:
    """Who may open the code's screen: the board and the manager (board and
    owners' meetings), the committee's chair (a committee meeting)."""
    if meeting.kind == MeetingKind.COMMITTEE:
        return runs(user, meeting)
    return meeting.kind in ALWAYS_ON and can(user, "meeting.manage")


def may_see_list(user, meeting) -> bool:
    if meeting.kind == MeetingKind.COMMITTEE:
        qr = MeetingQR.objects.filter(meeting=meeting).first()
        if qr is None or not qr.committee_id:
            return False
        from governance.services import is_committee_member

        return can(user, "meeting.manage") or is_committee_member(user, qr.committee)
    return can(user, "meeting.manage")


# --- Steps -------------------------------------------------------------------------------------


def arrive(meeting, code: str, *, actor, request=None) -> tuple[MeetingArrival, bool]:
    """ "I'm here" after scanning the code: (the arrival, whether it is new).
    Once per person; refused after the meeting ends or with a code the
    meeting did not show."""
    require(actor, "meeting.arrive", request=request)
    if not Meeting.objects.for_user(actor).filter(pk=meeting.pk).exists():
        raise CheckInError("This meeting is not open to you.")
    if not applies(meeting):
        raise CheckInError("This meeting has no check-in code.")
    if ended(meeting):
        raise CheckInError("This meeting has ended: check-in is closed.")
    if not is_open(meeting):
        raise CheckInError(
            f"Check-in opens {OPENS_EARLY_MINUTES} minutes before the meeting starts."
        )
    if not code_ok(meeting, code):
        raise CheckInError(
            "This code is out of date or not this meeting's: scan the code on the screen again."
        )
    me = _person(actor)
    if me is None:
        raise CheckInError("Your login is not linked to a person in the directory.")
    return _record(meeting, me, ArrivalHow.QR, actor, request)


def _record(meeting, person, how, actor, request) -> tuple[MeetingArrival, bool]:
    existing = MeetingArrival.objects.filter(meeting=meeting, person=person).first()
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            arrival = MeetingArrival.objects.create(
                meeting=meeting, person=person, how=how, added_by=actor
            )
    except IntegrityError:
        return MeetingArrival.objects.get(meeting=meeting, person=person), False
    record_event(
        "meeting.arrived",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "arrival_id": arrival.pk, "how": how},
    )
    return arrival, True


def add_walk_in(meeting, person_id, *, actor, request=None) -> MeetingArrival:
    """The board member running the meeting (a committee meeting: its
    chair) adds someone who came without scanning, recorded as added by
    them. Only people in the directory; never after the meeting ends."""
    require(actor, "meeting.view", request=request)
    if not runs(actor, meeting):
        raise CheckInError("Only the person running the meeting adds a walk-in.")
    if not applies(meeting):
        raise CheckInError("This meeting has no check-in.")
    if ended(meeting):
        raise CheckInError("This meeting has ended: check-in is closed.")
    try:
        pk = int(person_id)
    except (TypeError, ValueError):
        raise CheckInError("Choose who came.") from None
    with system_access("check-in: walk-in person"):
        person = Person.objects.filter(pk=pk).first()
    if person is None or pk not in {p["pk"] for p in walk_in_choices(meeting)}:
        raise CheckInError("Choose who came.")
    arrival, new = _record(meeting, person, ArrivalHow.WALK_IN, actor, request)
    if not new:
        raise CheckInError("Already checked in.")
    return arrival


def walk_in_choices(meeting) -> list[dict]:
    """Who can be added by hand: current owners (an owners' or board
    meeting), the committee's members (a committee meeting), serving board
    members; never someone already checked in."""
    from community.models import Ownership
    from governance import agenda

    came = set(MeetingArrival.objects.filter(meeting=meeting).values_list("person_id", flat=True))
    with system_access("check-in: walk-in choices"):
        if meeting.kind == MeetingKind.COMMITTEE:
            qr = MeetingQR.objects.filter(meeting=meeting).first()
            ids = set(
                CommitteeMembership.objects.active()
                .filter(committee_id=qr.committee_id if qr else None)
                .values_list("person_id", flat=True)
            )
        else:
            ids = set(Ownership.objects.active().values_list("person_id", flat=True))
        ids |= {p.pk for p in agenda.serving_people()}
        people = Person.objects.filter(pk__in=ids - came).order_by("display_name", "pk")
        return [{"pk": p.pk, "name": p.display_name} for p in people]


def set_committee_code(meeting, committee_id, *, on: bool, actor, request=None) -> MeetingQR:
    """A committee meeting's chair turns its check-in code on or off."""
    require(actor, "meeting.view", request=request)
    if meeting.kind != MeetingKind.COMMITTEE:
        raise CheckInError("Board and owners' meetings always have their check-in code.")
    try:
        committee_id = int(committee_id)
    except (TypeError, ValueError):
        raise CheckInError("Choose your committee.") from None
    if not committee_chaired(actor, committee_id):
        raise CheckInError("Only the committee's chair turns its check-in code on or off.")
    # 0.90.0 review C-4: a meeting of one committee is never claimed by
    # another committee's chair.
    if meeting.committee_id and meeting.committee_id != committee_id:
        raise CheckInError("Only the chair of this meeting's committee turns its code on or off.")
    if ended(meeting):
        raise CheckInError("This meeting has ended.")
    qr = code_record(meeting)
    with transaction.atomic():
        qr = MeetingQR.objects.select_for_update().get(pk=qr.pk)
        if qr.committee_id and qr.committee_id != committee_id:
            raise CheckInError("Another committee runs this meeting's check-in.")
        MeetingQR.objects.filter(pk=qr.pk).update(
            enabled=bool(on),
            committee_id=committee_id,
            changed_by=actor,
            changed_at=timezone.now(),
        )
        record_event(
            "meeting.checkin_code_set",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk, "committee_id": committee_id, "on": bool(on)},
        )
    qr.refresh_from_db()
    return qr


# --- Reading -----------------------------------------------------------------------------------


def _counted(meeting):
    """The meeting's arrivals not marked "Not present" (E-3)."""
    return MeetingArrival.objects.filter(meeting=meeting, reversal__isnull=True)


def not_present(meeting, arrival_id, *, reason: str, actor, request=None):
    """E-3: the person running the meeting marks a check-in "Not present"
    (an append-only reversal, with a reason). Audit: ids only."""
    require(actor, "meeting.view", request=request)
    if not runs(actor, meeting):
        raise CheckInError("Only the person running the meeting marks someone not present.")
    if ended(meeting):
        raise CheckInError("This meeting has ended: check-in is closed.")
    reason = single_line(reason)[:300]
    if not reason:
        raise CheckInError("Say why: for example, checked in from home but not at the meeting.")
    try:
        pk = int(arrival_id)
    except (TypeError, ValueError):
        raise CheckInError("Choose who is not present.") from None
    with transaction.atomic():
        # MeetingArrival is append-only: the runtime role cannot take a row
        # lock on it (no UPDATE grant), so serialise on an advisory lock for
        # the arrival (core.locks.lock), then read it; the reversal's
        # one-to-one key refuses a second one either way.
        locks.lock(MeetingArrival, pk)
        arrival = _counted(meeting).filter(pk=pk).first()
        if arrival is None:
            raise CheckInError("Choose who is not present.")
        reversal = MeetingArrivalReversal.objects.create(
            arrival=arrival, reason=reason, reversed_by=actor
        )
        record_event(
            "meeting.arrival_reversed",
            actor=actor,
            request=request,
            target=meeting,
            metadata={
                "meeting_id": meeting.pk,
                "arrival_id": arrival.pk,
                "reversal_id": reversal.pk,
            },
        )
    return reversal


def arrivals(meeting) -> list[dict]:
    """Who checked in and when, in arrival order (names for the board's
    page and the minutes); "Not present" ones left out (E-3)."""
    rows = list(_counted(meeting).order_by("arrived_at", "pk"))
    with system_access("check-in: names"):
        names = dict(
            Person.objects.filter(pk__in=[r.person_id for r in rows]).values_list(
                "pk", "display_name"
            )
        )
    return [
        {
            "id": r.pk,
            "person_id": r.person_id,
            "name": names.get(r.person_id, ""),
            "at": r.arrived_at,
            "how": r.how,
            "walk_in": r.how == ArrivalHow.WALK_IN,
        }
        for r in rows
    ]


def arrived_person_ids(meeting) -> set[int]:
    """Who counts as present (quorum): "Not present" ones left out (E-3)."""
    return set(_counted(meeting).values_list("person_id", flat=True))


def my_arrival(meeting, user) -> MeetingArrival | None:
    me = _person(user)
    if me is None:
        return None
    return MeetingArrival.objects.filter(meeting=meeting, person=me).first()


def qr_svg(url: str) -> str:
    """The code as an inline SVG (segno; no external request). It carries a
    viewBox and no fixed width or height, so the page scales it to fit
    without clipping (a clipped code could not be scanned, 0.91.0), with the
    standard four-module quiet zone."""
    import io

    import segno

    out = io.BytesIO()
    segno.make(url, error="m", micro=False).save(
        out, kind="svg", scale=8, border=4, xmldecl=False, svgns=True, omitsize=True
    )
    return out.getvalue().decode()
