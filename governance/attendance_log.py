"""A meeting's attendance log (owner 2026-12-16).

"The attendance log should capture when each person joined and when they
left, as well as how they joined and anything else that would be good for
analytics" ... "It's a log to go with the minutes to show attendance."

Every join and leave is an append-only ``AttendanceEvent``: when, how (QR
code, "I'm here", by phone, added by the chair; tapped "I'm leaving", marked
as left by the chair), where (in the room, online, on the phone), the kind
of device (phone or computer, a category only: never an IP address, browser
or location), the person's role and homes as they were then. Someone with
no "left" line was there until the meeting ended. Someone who leaves and
comes back has a second pair.

The screens show only names, the first line of each person's address and
the homes represented (``governance.checkin``); the log itself is read as a
PDF and a spreadsheet beside the minutes, by the board and the manager
(``meeting.manage``). The audit carries ids only.

Leaving is recorded for the log only: it does not change who counts toward
a quorum (that rule is unchanged).
"""

from __future__ import annotations

import csv
import io

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from community.models import Person
from core import locks
from core.policy import can
from core.scoping import system_access
from governance.models import (
    AttendanceDevice,
    AttendanceEvent,
    AttendanceHow,
    AttendanceKind,
    AttendanceWhere,
    LiveMeeting,
)

WHERE_CHOICES = (AttendanceWhere.ROOM, AttendanceWhere.ONLINE)


class AttendanceError(ValueError):
    pass


# --- What is recorded --------------------------------------------------------------------------


def device_of(request) -> str:
    """The kind of device only ("phone" or "computer") from the browser's
    own description; nothing else of it is kept."""
    if request is None:
        return ""
    agent = (request.META.get("HTTP_USER_AGENT") or "")[:400]
    if not agent:
        return ""
    if any(word in agent for word in ("Mobi", "Android", "iPhone", "iPad", "Tablet")):
        return AttendanceDevice.PHONE
    return AttendanceDevice.COMPUTER


def clean_where(value) -> str:
    value = (value or "").strip()
    return value if value in AttendanceWhere.values else ""


def _on(meeting):
    return timezone.localtime(meeting.starts_at).date()


def _roles(person_id: int, homes: list[dict], on) -> str:
    """The person's roles on the day, for the log: owner, household member,
    tenant, board, manager, committee; "guest" when none."""
    from community.models import BoardSeat, Role, RoleAssignment
    from governance.models import CommitteeMembership

    out = []
    ties = {h["tie"] for h in homes}
    if "owner" in ties:
        out.append("owner")
    if "authorized" in ties:
        out.append("household member")
    if "tenant" in ties:
        out.append("tenant")
    with system_access("attendance log: the person's roles on the day"):
        if BoardSeat.objects.active(on).filter(person_id=person_id).exists():
            out.append("board")
        if (
            RoleAssignment.objects.active(on)
            .filter(person_id=person_id, role=Role.MANAGER)
            .exists()
        ):
            out.append("manager")
        if CommitteeMembership.objects.active().filter(person_id=person_id).exists():
            out.append("committee")
    return ", ".join(out) or "guest"


def _last(meeting, person_id) -> AttendanceEvent | None:
    return (
        AttendanceEvent.objects.filter(meeting=meeting, person_id=person_id)
        .order_by("-at", "-pk")
        .first()
    )


def is_in(meeting, person_id) -> bool:
    last = _last(meeting, person_id)
    return last is not None and last.kind == AttendanceKind.JOINED


def log_join(meeting, person_id, how, *, where="", actor, request=None, own=True, at=None):
    """Record that someone joined, unless they are already in. ``own``: the
    person did it on their own device (their device kind is kept); the
    chair adding someone keeps none."""
    from governance.checkin import homes_of

    with transaction.atomic():
        locks.lock(AttendanceEvent, meeting.pk * 1_000_003 + int(person_id))
        if is_in(meeting, person_id):
            return None
        on = _on(meeting)
        homes = homes_of([person_id], on).get(person_id, [])
        event = AttendanceEvent.objects.create(
            meeting=meeting,
            person_id=person_id,
            kind=AttendanceKind.JOINED,
            at=at or timezone.now(),
            how=how,
            where=clean_where(where),
            device=device_of(request) if own else "",
            role=_roles(person_id, homes, on)[:80],
            homes=[{"lot_id": h["lot_id"], "label": h["label"], "tie": h["tie"]} for h in homes],
            recorded_by=actor,
        )
    record_event(
        "meeting.attendance_joined",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "event_id": event.pk, "how": how},
    )
    return event


def log_leave(meeting, person_id, how, *, actor, request=None):
    """Record that someone left (they tapped "I'm leaving", or the person
    running the meeting marked it). Refused when they are not in."""
    with transaction.atomic():
        locks.lock(AttendanceEvent, meeting.pk * 1_000_003 + int(person_id))
        last = _last(meeting, person_id)
        if last is None or last.kind != AttendanceKind.JOINED:
            raise AttendanceError("Not here now.")
        event = AttendanceEvent.objects.create(
            meeting=meeting,
            person_id=person_id,
            kind=AttendanceKind.LEFT,
            how=how,
            where=last.where,
            device=device_of(request) if how == AttendanceHow.SELF else "",
            role=last.role,
            homes=last.homes,
            recorded_by=actor,
        )
    record_event(
        "meeting.attendance_left",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"meeting_id": meeting.pk, "event_id": event.pk, "how": how},
    )
    return event


def leave(meeting, *, actor, request=None):
    """ "I'm leaving": the signed-in person, while the meeting is on."""
    from governance import checkin

    if checkin.ended(meeting):
        raise AttendanceError("This meeting has ended.")
    me = checkin._person(actor)
    if me is None:
        raise AttendanceError("Your login is not linked to a person in the directory.")
    return log_leave(meeting, me.pk, AttendanceHow.SELF, actor=actor, request=request)


def mark_left(meeting, person_id, *, actor, request=None):
    """The person running the meeting marks someone as having left."""
    from governance import checkin

    if not checkin.runs(actor, meeting):
        raise AttendanceError("Only the person running the meeting marks someone as left.")
    if checkin.ended(meeting):
        raise AttendanceError("This meeting has ended.")
    try:
        pk = int(person_id)
    except (TypeError, ValueError):
        raise AttendanceError("Choose who left.") from None
    return log_leave(meeting, pk, AttendanceHow.CHAIR, actor=actor, request=request)


# --- Reading the log ---------------------------------------------------------------------------


def may_read(user) -> bool:
    return can(user, "meeting.manage")


def meeting_end(meeting):
    """When the meeting ended, for those still there: the live meeting's end,
    now while it is still on, else its end time (one hour after the start
    when none was given)."""
    from governance import checkin

    live = LiveMeeting.objects.filter(meeting=meeting).first()
    if live is not None and live.ended_at is not None:
        return live.ended_at
    if not checkin.ended(meeting):
        return timezone.now()  # still on: those there are there until now
    return meeting.ends_at_or_default


def visits(meeting) -> list[dict]:
    """One row per visit (a join and the leave that follows it), in the
    order people arrived; a visit with no leave ran to the meeting's end."""
    events = list(AttendanceEvent.objects.filter(meeting=meeting).order_by("at", "pk"))
    with system_access("attendance log: names, for the board's log"):
        names = dict(
            Person.objects.filter(pk__in={e.person_id for e in events}).values_list(
                "pk", "display_name"
            )
        )
    end = meeting_end(meeting)
    rows, open_rows = [], {}
    for e in events:
        if e.kind == AttendanceKind.JOINED:
            row = {
                "person_id": e.person_id,
                "name": names.get(e.person_id, ""),
                "homes": e.homes,
                "home": "; ".join(h["label"] for h in e.homes),
                "role": e.role,
                "joined": e.at,
                "how_joined": e.get_how_display(),
                "where": e.get_where_display() if e.where else "",
                "device": e.get_device_display() if e.device else "",
                "left": None,
                "how_left": "",
            }
            rows.append(row)
            open_rows[e.person_id] = row
        else:
            row = open_rows.pop(e.person_id, None)
            if row is not None:
                row["left"] = e.at
                row["how_left"] = e.get_how_display()
    for row in rows:
        if row["left"] is None:
            row["left"] = max(end, row["joined"])
            row["how_left"] = "There at the end"
        row["minutes"] = max(0, round((row["left"] - row["joined"]).total_seconds() / 60))
    return rows


def summary(meeting, rows=None) -> dict:
    """The log's totals: people, homes represented by an owner (a home
    counted once, of the homes with an owner on the meeting's date, D175),
    where people were, their devices, who came late or left early."""
    from community import owned_homes

    rows = visits(meeting) if rows is None else rows
    people = {r["person_id"] for r in rows}
    owner_lots = {h["lot_id"] for r in rows for h in r["homes"] if h["tie"] == "owner"}
    other_lots = {h["lot_id"] for r in rows for h in r["homes"]} - owner_lots
    eligible = owned_homes.counted_homes(_on(meeting))
    end = meeting_end(meeting)
    first = {}
    for r in rows:
        first.setdefault(r["person_id"], r)
    count = lambda key, value: len({r["person_id"] for r in rows if r[key] == value})  # noqa: E731
    peak, at = 0, []
    for r in rows:
        at += [(r["joined"], 1), (r["left"], -1)]
    now = 0
    for _, step in sorted(at, key=lambda x: (x[0], x[1])):
        now += step
        peak = max(peak, now)
    per_person = {}
    for r in rows:
        per_person[r["person_id"]] = per_person.get(r["person_id"], 0) + r["minutes"]
    return {
        "people": len(people),
        "represented": len(owner_lots),
        "of": eligible,
        "percent": round(100 * len(owner_lots) / eligible) if eligible else 0,
        "other_homes": len(other_lots),
        "no_home": len({r["person_id"] for r in rows if not r["homes"]}),
        "room": count("where", AttendanceWhere.ROOM.label),
        "online": count("where", AttendanceWhere.ONLINE.label),
        "phone": count("where", AttendanceWhere.PHONE.label),
        "on_phone_device": count("device", AttendanceDevice.PHONE.label),
        "on_computer": count("device", AttendanceDevice.COMPUTER.label),
        "late": sum(1 for r in first.values() if r["joined"] > meeting.starts_at),
        "left_early": len(
            {r["person_id"] for r in rows if r["how_left"] != "There at the end"}
            - {r["person_id"] for r in rows if r["how_left"] == "There at the end"}
        ),
        "peak": peak,
        "average_minutes": round(sum(per_person.values()) / len(per_person)) if per_person else 0,
        "ended": end,
    }


def summary_lines(s: dict) -> list[str]:
    return [
        f"Homes represented by an owner: {s['represented']} of {s['of']} ({s['percent']}%)",
        f"Other homes with only a household member or tenant there: {s['other_homes']}",
        f"People: {s['people']} (no home on record: {s['no_home']}); most there at once: "
        f"{s['peak']}",
        f"In the room: {s['room']}; online: {s['online']}; on the phone: {s['phone']}",
        f"On a phone or tablet: {s['on_phone_device']}; on a computer: {s['on_computer']}",
        f"Arrived after the start: {s['late']}; left before the end: {s['left_early']}; "
        f"average time there: {s['average_minutes']} min",
    ]


COLUMNS = [
    "Name",
    "Home",
    "Role",
    "Joined",
    "How joined",
    "Where",
    "Device",
    "Left",
    "How left",
    "Minutes",
]


def _time(value) -> str:
    return timezone.localtime(value).strftime("%-I:%M %p") if value else ""


def _cells(r) -> list[str]:
    return [
        r["name"],
        r["home"],
        r["role"],
        _time(r["joined"]),
        r["how_joined"],
        r["where"],
        r["device"],
        _time(r["left"]),
        r["how_left"],
        str(r["minutes"]),
    ]


def _safe_cell(value: str) -> str:
    # A spreadsheet runs a cell starting with = + - @ as a formula.
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def as_csv(meeting) -> str:
    rows = visits(meeting)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([_safe_cell(meeting.title)])
    writer.writerow([timezone.localtime(meeting.starts_at).strftime("%B %-d, %Y %-I:%M %p")])
    for line in summary_lines(summary(meeting, rows)):
        writer.writerow([_safe_cell(line)])
    writer.writerow([])
    writer.writerow(COLUMNS)
    for r in rows:
        writer.writerow([_safe_cell(c) for c in _cells(r)])
    return out.getvalue()


_SHORT_HOW = {
    "QR code": "QR code",
    "I'm here on the live page": "I'm here",
    "Marked present by phone": "By phone",
    "Added by the chair": "Chair",
    "Tapped I'm leaving": "Left",
    "Marked as left by the chair": "Chair",
    "There at the end": "At end",
}


_SHORT_WHERE = {"In the room": "Room", "Online": "Online", "On the phone": "Phone"}


def as_pdf(meeting) -> bytes:
    """The log as a printable PDF (the house PDF writer), to keep with the
    minutes: the totals, then one row per visit."""
    from community.models import CommunityProfile
    from core import pdf

    rows = visits(meeting)
    when = timezone.localtime(meeting.starts_at)
    parts = [*pdf.letterhead(CommunityProfile.get().legal_name)]
    parts.append(("heading", pdf.plain(f"Attendance log: {meeting.title}")))
    parts.append(("normal", pdf.plain(when.strftime("%A, %B %-d, %Y, %-I:%M %p"))))
    parts.append(("gap", ""))
    for line in summary_lines(summary(meeting, rows)):
        parts.append(("normal", pdf.plain(line)))
    parts.append(("gap", ""))
    cols = [
        (pdf.FLEX, "<"),
        (8, "<"),
        (8, "<"),
        (4, ">"),
        (8, "<"),
        (6, "<"),
        (6, "<"),
        (8, "<"),
    ]
    head = ["Name and home", "Joined", "Left", "Min", "How", "Out", "Where", "Device"]
    parts.append(("rowhead", pdf.plain(pdf.grid(head, cols))))
    if not rows:
        parts.append(("normal", "Nobody was recorded as attending."))
    for r in rows:
        cells = [
            f"{r['name']}: {r['home'] or 'no home on record'}",
            _time(r["joined"]),
            _time(r["left"]),
            str(r["minutes"]),
            _SHORT_HOW.get(r["how_joined"], r["how_joined"]),
            _SHORT_HOW.get(r["how_left"], r["how_left"]),
            _SHORT_WHERE.get(r["where"], r["where"]),
            r["device"].split(" ")[0],
        ]
        for line in pdf.grid_rows([pdf.plain(c) for c in cells], cols, max_lines=3):
            parts.append(("row", line))
    parts.append(("gap", ""))
    parts.append(
        (
            "note",
            "A home counts once however many people came from it. Homes and roles are as "
            'on the meeting\'s date; Out "At end" means there until the meeting ended. '
            "The spreadsheet copy adds each person's role.",
        )
    )
    return pdf.render(parts, title=f"Attendance log: {meeting.title}")


def my_status(meeting, user) -> dict | None:
    """The meeting page's attendance card for the signed-in person while the
    meeting is on (owner 2026-12-16: their own status, "I'm leaving" and the
    homes represented; never a list of other people)."""
    from governance import checkin

    if not checkin.applies(meeting) or checkin.ended(meeting) or not checkin.is_open(meeting):
        return None
    me = checkin._person(user)
    if me is None:
        return None
    events = AttendanceEvent.objects.filter(meeting=meeting, person_id=me.pk)
    if not events.exists():
        return None
    homes = checkin.homes_summary(meeting)
    return {"in": is_in(meeting, me.pk), "represented": homes["represented"], "of": homes["of"]}
