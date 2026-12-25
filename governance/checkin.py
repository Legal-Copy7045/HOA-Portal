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


def arrive(
    meeting, code: str, *, actor, request=None, where: str = ""
) -> tuple[MeetingArrival, bool]:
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
    arrival, new = _record(meeting, me, ArrivalHow.QR, actor, request)
    if not new and arrival.person_id and _reversed(arrival):
        return arrival, new
    # The attendance log (owner 2026-12-16): joined, how, where, device; a
    # scan after "I'm leaving" starts a second visit.
    from governance import attendance_log

    attendance_log.log_join(
        meeting, me.pk, attendance_log.AttendanceHow.QR, where=where, actor=actor, request=request
    )
    return arrival, new


def _reversed(arrival) -> bool:
    return MeetingArrivalReversal.objects.filter(arrival=arrival).exists()


def _record(meeting, person, how, actor, request) -> tuple[MeetingArrival, bool]:
    existing = (
        MeetingArrival.objects.unscoped("record: arrivals")
        .filter(meeting=meeting, person=person)
        .first()
    )
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            arrival = MeetingArrival.objects.unscoped("record: arrivals").create(
                meeting=meeting, person=person, how=how, added_by=actor
            )
    except IntegrityError:
        return MeetingArrival.objects.unscoped("record: arrivals").get(
            meeting=meeting, person=person
        ), False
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
    from governance import attendance_log

    attendance_log.log_join(
        meeting,
        person.pk,
        attendance_log.AttendanceHow.WALK_IN,
        where=attendance_log.AttendanceWhere.ROOM,
        actor=actor,
        request=request,
        own=False,
    )
    return arrival


def walk_in_choices(meeting) -> list[dict]:
    """Who can be added by hand: current owners (an owners' or board
    meeting), the committee's members (a committee meeting), serving board
    members; never someone already checked in."""
    from community.models import Ownership
    from governance import agenda

    came = set(
        MeetingArrival.objects.unscoped("walk in choices: arrivals")
        .filter(meeting=meeting)
        .values_list("person_id", flat=True)
    )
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
    return MeetingArrival.objects.unscoped("counted: arrivals").filter(
        meeting=meeting, reversal__isnull=True
    )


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
        from governance import live_meeting

        try:
            live_meeting.refuse_not_present_after_voting(meeting, arrival.person_id)
        except live_meeting.LiveMeetingError as exc:
            raise CheckInError(str(exc)) from exc
        reversal = MeetingArrivalReversal.objects.create(
            arrival=arrival, reason=reason, reversed_by=actor
        )
        from governance import attendance_log

        # Aikido review (0.123.0): also after they left or their page went
        # quiet, so presence (which counts after leaving) ends here too.
        attendance_log.mark_not_present(meeting, arrival.person_id, actor=actor, request=request)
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


# --- Attendance by home (owner 2026-12-16: "show and log all the people that
# signed in and their property, so we can measure homeowner attendance") -----


_TIE_WORDS = {
    "owner": "owner",
    "authorized": "household member",
    "tenant": "tenant",
    "view_only": "view-only contact",
}


def homes_of(person_ids, on) -> dict[int, list[dict]]:
    """Each person's homes on ``on`` (the meeting's date): the homes they own,
    then those where they are a household member or tenant on the account.
    ``{person_id: [{"lot_id", "label", "tie", "tie_words"}]}``; nobody with
    no home (the manager, a vendor) is left out."""
    from community.models import AccountContact, Lot, Ownership

    ids = set(person_ids)
    if not ids:
        return {}
    out: dict[int, list[dict]] = {}
    seen: set[tuple[int, int]] = set()
    with system_access("attendance: the homes of who came"):
        pairs = [
            (pid, lid, "owner")
            for pid, lid in Ownership.objects.active(on)
            .filter(person_id__in=ids)
            .values_list("person_id", "lot_id")
        ]
        pairs += list(
            AccountContact.objects.active(on)
            .filter(person_id__in=ids)
            .values_list("person_id", "account__lot_id", "kind")
        )
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p[1] for p in pairs})}
    for pid, lid, tie in pairs:
        if (pid, lid) in seen or lid not in lots:
            continue
        seen.add((pid, lid))
        out.setdefault(pid, []).append(
            {
                "lot_id": lid,
                "label": lots[lid].label,
                "lot_ref": lots[lid].lot_ref,
                "sort": lots[lid].number,
                "tie": tie,
                "tie_words": _TIE_WORDS.get(tie, tie),
            }
        )
    for homes in out.values():
        homes.sort(key=lambda h: (h["tie"] != "owner", h["sort"]))
    return out


def attendance(meeting) -> list[dict]:
    """Everyone recorded as there, once each, in arrival order: QR check-ins
    and walk-ins (less any marked "Not present", E-3) and, for a meeting run
    live, board members' "I'm here" or present-by-phone check-ins. Each row
    carries the person's homes on the meeting's date (``homes_of``)."""
    from governance.models import CheckInHow, MeetingCheckIn

    rows: dict[int, dict] = {}
    for r in arrivals(meeting) if applies(meeting) else []:
        how = "Added by the chair" if r["walk_in"] else "QR code"
        rows[r["person_id"]] = {**r, "how_words": how}
    live = LiveMeeting.objects.filter(meeting=meeting).first()
    if live is not None:
        check_ins = (
            MeetingCheckIn.objects.unscoped("attendance: check-ins")
            .filter(meeting=meeting, checked_in_at__gte=live.started_at)
            .order_by("checked_in_at", "pk")
        )
        from governance import attendance_log

        away = attendance_log.not_present_ids(meeting)  # the chair's "Not present" wins
        extra = [c for c in check_ins if c.person_id not in rows and c.person_id not in away]
        with system_access("attendance: names of board members who checked in"):
            names = dict(
                Person.objects.filter(pk__in={c.person_id for c in extra}).values_list(
                    "pk", "display_name"
                )
            )
        for c in extra:
            if c.person_id in rows:
                # A member's own check-in wins over a "present by phone" mark;
                # the earliest time stays.
                if c.how == CheckInHow.DEVICE:
                    rows[c.person_id]["how"] = c.how
                    rows[c.person_id]["how_words"] = "On the live page"
                continue
            rows[c.person_id] = {
                "id": None,
                "person_id": c.person_id,
                "name": names.get(c.person_id, ""),
                "at": c.checked_in_at,
                "how": c.how,
                "walk_in": False,
                "how_words": "By phone" if c.how == CheckInHow.PHONE else "On the live page",
            }
    # Owner 2026-12-16: everyone else the attendance log shows as having
    # joined (the meeting page open while live, the portal's join link).
    from governance import attendance_log
    from governance.models import AttendanceEvent, AttendanceKind

    more = attendance_log.present_ids(meeting) - set(rows)
    if more:
        firsts: dict[int, AttendanceEvent] = {}
        for e in (
            AttendanceEvent.objects.unscoped("attendance: attendance events")
            .filter(meeting=meeting, person_id__in=more, kind=AttendanceKind.JOINED)
            .order_by("at", "pk")
        ):
            firsts.setdefault(e.person_id, e)
        with system_access("attendance: names of who joined online or had the page open"):
            names = dict(
                Person.objects.filter(pk__in=list(firsts)).values_list("pk", "display_name")
            )
        for pid, e in firsts.items():
            rows[pid] = {
                "id": None,
                "person_id": pid,
                "name": names.get(pid, ""),
                "at": e.at,
                "how": e.how,
                "walk_in": False,
                "how_words": e.get_how_display(),
            }
    on = timezone.localtime(meeting.starts_at).date()
    homes = homes_of(rows, on)
    out = sorted(rows.values(), key=lambda r: (r["at"], r["person_id"]))
    for r in out:
        r["homes"] = homes.get(r["person_id"], [])
    return out


def homes_summary(meeting, rows=None) -> dict:
    """Homeowner attendance: homes with at least one owner there (a home
    with two owners there counts once), against the homes with an owner on
    the meeting's date (D175, the quorum count); homes there only through a
    household member or tenant are counted apart, never as represented."""
    from community import owned_homes

    rows = attendance(meeting) if rows is None else rows
    on = timezone.localtime(meeting.starts_at).date()
    owner_lots = {h["lot_id"] for r in rows for h in r["homes"] if h["tie"] == "owner"}
    other_lots = {h["lot_id"] for r in rows for h in r["homes"]} - owner_lots
    eligible = owned_homes.counted_homes(on)
    return {
        "people": len(rows),
        "owners": sum(1 for r in rows if any(h["tie"] == "owner" for h in r["homes"])),
        "represented": len(owner_lots),
        "of": eligible,
        "percent": round(100 * len(owner_lots) / eligible) if eligible else 0,
        "other_homes": len(other_lots),
        "no_home": sum(1 for r in rows if not r["homes"]),
    }


def may_see_homes(user, meeting) -> bool:
    """Who sees each attendee's home and the homes count: the board and the
    manager, and the person running the meeting; a committee's members see
    names only."""
    return can(user, "meeting.manage") or runs(user, meeting)


def arrived_person_ids(meeting) -> set[int]:
    """Who counts as present (quorum): "Not present" ones left out (E-3)."""
    return set(_counted(meeting).values_list("person_id", flat=True))


def my_arrival(meeting, user) -> MeetingArrival | None:
    me = _person(user)
    if me is None:
        return None
    return (
        MeetingArrival.objects.unscoped("my arrival: arrivals")
        .filter(meeting=meeting, person=me)
        .first()
    )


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
