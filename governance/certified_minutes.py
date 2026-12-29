"""A certified PDF of approved minutes for a bank or anyone else outside the
association (D-MINUTES-COPY, owner 2026-12-23: "generate a PDF of minutes, with
the acceptance of the minutes, the attendees and their roles"; mockup approved
the same day).

What it says: each board member with the office held on the day of the meeting
and whether they were present, the minutes, how and when the board approved
them, and the Secretary's certificate. Minutes written at a live meeting print
in full from the approved text. Any other minutes (uploaded, or attached from
Documents) keep their own pages, behind a cover page.

Who: the Secretary signs it (the President while no
Secretary can sign in);
the board and the manager download it. The signature is an electronic one, as
on Signatures: a fresh passkey or authenticator check is recorded when there is
one, never required (D168).

Attendance: the signer confirms it. For a live meeting it is filled in from the
attendance records; the portal has none for uploaded minutes. The office comes
from the register for that day and can be chosen only where the register has no
office for that day. When the approved text states who was present, a different
answer is refused, so the table never contradicts the minutes.

Kept: append-only (``CertifiedMinutes``), with its SHA-256 and an ``M-`` code,
filed board only in "Certified minutes". A mistake is corrected by signing
another copy; Verify says the earlier one was replaced. Never for an executive
session, or for minutes only the board may read. The copy itself stays board only
in the library (``documents.services.move_document``).
"""

from __future__ import annotations

import datetime
import hashlib
import io
import logging
import re
import secrets
import textwrap
from dataclasses import dataclass, field
from itertools import zip_longest

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import capacity, pdf, policy
from core.locks import lock
from core.policy import SYSTEM
from core.scoping import system_access
from governance import vote_record
from governance.models import (
    OWNER_MEETING_KINDS,
    CertifiedMinutes,
    LiveMinutes,
    LiveMinutesApproval,
    Meeting,
    MeetingKind,
    MinutesApproval,
)

FOLDER = "Certified minutes"
COVER_BYTES = 500_000  # room for the cover page under the upload limit
REF_RE = re.compile(r"^M-[0-9A-Z]{10}$")
KINDS = {MeetingKind.BOARD, *OWNER_MEETING_KINDS}
OWN_DEVICE_NOTE = "Approved on each board member's own device"  # live_minutes._publish
_PRESENT, _ABSENT = "Present (board): ", "Absent (board): "
_ITEM = re.compile(r"^E?\d{1,3}\. ")
_WHERE = {"room": "In the room", "online": "Online", "phone": "By phone"}
# Short enough for the table's last column; a known place replaces it.
_HOW = {
    "device": "Own device",
    "phone": "By phone",
    "qr": "QR code",
    "walk_in": "Added by chair",
    "portal": "In the portal",
}


logger = logging.getLogger(__name__)


class CopyError(ValueError):
    pass


@dataclass
class Row:
    """One board member (or officer without a seat) on the attendance table."""

    person_id: int
    name: str
    office: str  # held on the day; "" when the register has none for that day
    present: bool | None = None  # None: the portal has no attendance for the meeting
    joined: str = ""  # "In the room, 6:58 PM"
    offices: list[str] = field(default_factory=list)  # to choose from when it has none
    optional: bool = False  # no seat on record for that day: on today's board, or an officer
    left_out: bool = False  # filled in for them while the register has others for that day
    suggested: str = ""
    seat: bool = True  # False: an officer who is no board member doesn't count for the quorum


@dataclass
class Approval:
    """How the board approved the minutes, from its records."""

    words: str
    head: tuple[str, ...] = ()
    rows: list[tuple[str, ...]] = field(default_factory=list)


def _day(d) -> str:
    return vote_record._day_words(d)


def _meeting_day(meeting) -> datetime.date:
    """The day it was held. Minutes assembled before that was used name the planned day in
    their title, and copies of them keep it (#681)."""
    from governance import live_meeting, live_minutes

    planned, held = timezone.localdate(meeting.starts_at), live_meeting.board_day(meeting)
    if planned == held:
        return held
    minutes = live_minutes.minutes_of(meeting)
    title = minutes.text.partition("\n")[0] if minutes is not None else ""
    return planned if live_minutes._day(meeting.starts_at) in title else held


# --- What can be copied, and who signs --------------------------------------------------------


def approval_of(meeting) -> MinutesApproval | None:
    from governance.services import minutes_approval

    return minutes_approval(meeting)


def _open_to_owners(approval) -> bool:
    from documents.models import Document, Visibility

    with system_access("certified minutes: the approved minutes"):
        return Document.objects.filter(
            pk=approval.document_id, visibility=Visibility.OWNERS
        ).exists()


def refusal(meeting) -> str:
    """Why no certified copy can be made of this meeting's minutes, or ""."""
    from documents import services as documents
    from governance import live_meeting as live

    if meeting.kind not in KINDS:
        return "Certified copies are made for board and owners' meetings only."
    approval = approval_of(meeting)
    if approval is None:
        return "The board approves the minutes first."
    if not _open_to_owners(approval):
        return "These minutes are board only, so no copy is made for anyone outside the board."
    if live.open_disputes(meeting).exists():
        return (
            "A vote recorded by phone at this meeting is disputed: settle it (My items) before "
            "a certified copy is made."
        )
    if from_text(meeting, approval) is None:
        if approval.version.content_type != "application/pdf":
            return (
                "These minutes are not a PDF. Save them as a PDF, add it as a new version in "
                "Documents and approve that version."
            )
        if documents.disposed(approval.version):
            return "This file was disposed of under the records retention schedule."
        if not documents.downloadable(approval.version):
            return "The minutes are waiting for the malware scan. Try again in a few minutes."
        if approval.version.size + COVER_BYTES > settings.DOCUMENT_MAX_BYTES:
            return (
                "This file is too large to add a cover page to. Add a smaller PDF as a new "
                "version in Documents and approve that version."
            )
        return _file_problem(approval.version)
    return ""


def _file_problem(version) -> str:
    """Why the approved file's own pages can't go into a copy, said before anyone signs.
    Read once for each file: the meeting's page asks on every view (#590)."""
    from django.core.cache import cache

    from documents import esign_pdf

    key = f"certified-minutes-file:{version.sha256}:{esign_pdf.MAX_PAGES}"
    kept = cache.get(key)
    if kept is None:
        try:
            with version.file.open("rb") as fh:
                data = fh.read()
        except Exception as exc:  # the file store's own errors: away, or the file is missing
            logger.warning(
                "certified_minutes.file_not_read", extra={"exc_type": type(exc).__name__}
            )
            # Never kept: it says nothing about the file, and the store comes back.
            return "The minutes file can't be read right now. Try again in a few minutes."
        kept = _read_problem(data)
        cache.set(key, kept, 30 * 24 * 3600)
    return kept


def _read_problem(data: bytes) -> str:
    from documents import esign_pdf

    try:
        # The copy's own limit: nothing is added to sign (``_with_file``).
        esign_pdf.page_count(data, limit=esign_pdf.MAX_PAGES)
    except esign_pdf.PdfProblem as exc:
        what, how = {
            "password": ("has a password", "Save it without one"),
            "long": (f"has more than {esign_pdf.MAX_PAGES} pages", "Save a shorter one"),
        }.get(exc.kind, ("can't be read as a PDF", "Save it as a PDF again"))
        return (
            f"The minutes file {what}, so no copy can be made of it. {how}, add it as a new "
            "version in Documents and approve that version."
        )
    return ""


def from_text(meeting, approval) -> LiveMinutes | None:
    """The live meeting's minutes when ``approval`` is of their text; None for
    uploaded minutes and for a corrected file approved since."""
    minutes = LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=False).first()
    if minutes is None:
        return None
    first = (
        MinutesApproval.objects.filter(meeting=meeting, recorded_at__lte=minutes.published_at)
        .order_by("-recorded_at", "-pk")
        .first()
    )
    return minutes if first is not None and first.pk == approval.pk else None


def _holders(office) -> set[int]:
    """The logins of whoever holds ``office`` with a board seat (only the board
    adopts minutes), while switched on (not suspended or locked)."""
    from community.models import OfficeHolding
    from community.services import has_board_seat

    with system_access("certified minutes: who signs"):
        holdings = OfficeHolding.objects.active().filter(
            office=office, person__user__is_active=True
        )
        return {
            h.person.user_id for h in holdings.select_related("person") if has_board_seat(h.person)
        }


def signer_office() -> str:
    """The office that signs: the Secretary, or the President while no
    Secretary can sign in to the portal."""
    from community.models import Office

    return Office.SECRETARY if _holders(Office.SECRETARY) else Office.PRESIDENT


def may_sign(user) -> bool:
    return policy.can(user, "minutes.adopt") and user.pk in _holders(signer_office())


def narrowed(user) -> bool:
    """Whether this person's office signs, but the board gave the adoption of
    minutes to other offices only (Board permissions)."""
    return not policy.can(user, "minutes.adopt") and user.pk in _holders(signer_office())


# --- Attendance --------------------------------------------------------------------------------


def _short(found) -> str:
    """The office of a ``core.capacity`` answer without the association's name."""
    if found is None:
        return ""
    suffix = f", {capacity.association_name()}"
    return found.line.removesuffix(suffix)


def rows_for(meeting) -> list[Row]:
    """The board on the day of the meeting. A live meeting's is on record. For
    other minutes the register may have been started later (a first meeting
    before the portal), so someone serving today without a seat that day is
    listed too: the signer leaves them out, or chooses the office."""
    from community.models import BoardSeat, Office, OfficeHolding, Person
    from governance import attendance_log
    from governance import live_meeting as live

    day = live.board_day(meeting)
    with system_access("certified minutes: the board on the day of the meeting"):
        seated = set(BoardSeat.objects.active(day).values_list("person_id", flat=True))
        ids = seated | set(OfficeHolding.objects.active(day).values_list("person_id", flat=True))
        # Where an officer needs no board seat, one without it is no board member and
        # doesn't count toward the quorum: left out unless the signer says otherwise (#571).
        no_seat = set() if settings.OFFICERS_REQUIRE_BOARD_SEAT else ids - seated
        known = live.live_of(meeting) is not None
        later = set()
        if not known or not ids:
            later = set(BoardSeat.objects.active().values_list("person_id", flat=True)) - ids
        people = list(Person.objects.filter(pk__in=ids | later).order_by("display_name", "pk"))
        present, joined = set(), {}
        if known:
            for a in live.attendance(meeting, on=day):
                if a["present"]:
                    present.add(a["person_id"])
                    joined[a["person_id"]] = _HOW.get(a["mode"], "") + (
                        f", {_time(a['at'])}" if a["at"] else ""
                    )
            for r in attendance_log.first_joins(meeting):
                present.add(r["person_id"])
                where = _WHERE.get(r["where"] or "")
                if where:
                    joined[r["person_id"]] = f"{where}, {_time(r['at'])}"
            gone = attendance_log.not_present_ids(meeting)
            present -= gone
        rows = []
        for p in people:
            office = _short(capacity.board_member(p, day))
            now = _short(capacity.board_member(p))
            # The register has no office that day (no seat, or a seat only
            # while an office is recorded from a later day): the signer says.
            choose = not office or (office == "Director" and now not in ("", "Director"))
            labels = [*Office.labels, "Director"]
            left_out = (p.pk in later and bool(ids)) or (p.pk in no_seat and bool(seated))
            rows.append(
                Row(
                    person_id=p.pk,
                    name=vote_record._name_at(p, live.held_at(meeting)),
                    office="" if choose else office,
                    present=(p.pk in present) if known and not left_out else None,
                    joined=joined.get(p.pk, "") if p.pk in present else "",
                    offices=list(dict.fromkeys([*([now] if now else []), *labels]))
                    if choose
                    else [],
                    suggested=office or now,
                    optional=p.pk in later or p.pk in no_seat,
                    left_out=left_out,
                    seat=p.pk not in no_seat,
                )
            )
    return rows


def shown(rows: list[Row]) -> str:
    """The people and offices a page lists, as a fingerprint for its form."""
    said = "|".join(f"{r.person_id}:{r.name}:{r.office}" for r in rows)
    return hashlib.sha256(said.encode()).hexdigest()


def _time(at) -> str:
    from governance.live_minutes import _time as words

    return words(at)


def confirmed(meeting, answers: dict) -> list[dict]:
    """The attendance as the signer confirmed it. ``answers``: person id to
    ("present", "absent" or, for someone the register has no seat for that
    day, "none"; and the office chosen where the register has none)."""
    out, held, chose = [], [], False
    for r in rows_for(meeting):
        there, chosen = answers.get(r.person_id, ("", ""))
        if there == "none" and r.optional:
            continue
        if there not in ("present", "absent"):
            raise CopyError(f"Say whether {r.name} was present or absent.")
        office = r.office
        if not office:
            if chosen not in r.offices:
                raise CopyError(f"Choose the office {r.name} held on the day of the meeting.")
            office, chose = chosen, True
        held += [o for o in office.split(" and ") if o != "Director"]
        present = there == "present"
        out.append(
            {
                "person_id": r.person_id,
                "name": r.name,
                "office": office,
                "present": present,
                "joined": r.joined if present else "",
                # Only where officers need no board seat (#622).
                **({} if r.seat else {"seat": False}),
            }
        )
    twice = next((o for o in held if held.count(o) > 1), None)
    if chose and twice:
        raise CopyError(f"Two people can't both be {twice} on the day of the meeting.")
    if not any(a["present"] and a.get("seat", True) for a in out):
        raise CopyError("At least one board member was present.")
    return out


def _known_names(attendance: list[dict]) -> dict[str, set[int]]:
    """Each name the minutes may give, and who has it. The text has the name of
    the day it was assembled, the table the name on the day of the meeting."""
    from community.models import Person

    names: dict[str, set[int]] = {}
    for a in attendance:
        names.setdefault(a["name"], set()).add(a["person_id"])
    with system_access("certified minutes: the names in the minutes"):
        for pk, name in Person.objects.filter(
            pk__in=[a["person_id"] for a in attendance]
        ).values_list("pk", "display_name"):
            names.setdefault(name, set()).add(pk)
    names.pop("", None)
    return names


def _names_in(line: str, names) -> set[str]:
    """The names ``line`` gives, the longest looked for first, so "Pat Lee" is
    not found inside "Pat Lee Smith"."""
    found = set()
    for name in sorted(names, key=lambda n: (-len(n), n)):
        line, times = re.subn(rf"(?<!\w){re.escape(name)}(?!\w)", "|", line)
        if times:
            found.add(name)
    return found


def _other_office(line: str, attendance: list[dict], names) -> str:
    """The name on ``line`` given an office that is not the one on the table
    (minutes from before 0.175 give none), or ""."""
    from community.models import Office

    label = "|".join(re.escape(x) for x in [*Office.labels, "Director"])
    for name in sorted(names, key=lambda n: (-len(n), n)):
        # Only a plain office, or two; "Secretary pro tem" is the chair's own
        # wording, which stays in the text.
        said = re.findall(
            rf"(?<!\w){re.escape(name)}, ((?:{label})(?: and (?:{label}))*)(?=\s*(?:[(;.,]|$))",
            line,
        )
        offices = [
            set(a["office"].split(" and ")) for a in attendance if a["person_id"] in names[name]
        ]
        if any(set(x.split(" and ")) not in offices for x in said):
            return name
        line = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "|", line)
    return ""


def _only_attendance(said: str, same: list[dict], names) -> dict[int, str] | None:
    """How each of ``same`` joined, when ``said`` (the line after its start) is
    just them, each with the office on the table and how they joined, as the
    portal writes it; None when it says anything else or leaves someone out."""
    from governance.live_minutes import _HOW_WORDS

    how = "|".join(re.escape(w) for w in _HOW_WORDS.values())
    rest, left, joined = said.strip().removesuffix("."), list(same), {}
    while left:
        for a in sorted(left, key=lambda a: -len(a["name"])):
            known = sorted((n for n, who in names.items() if a["person_id"] in who), key=len)
            words = "|".join(re.escape(n) for n in reversed(known))
            match = re.match(
                rf"(?:{words})(?:, {re.escape(a['office'])})?"
                rf"(?: \(((?:{how}), (?:\d{{1,2}}:\d\d [AP]M)?)\))?(?:[;,] |$)",
                rest,
            )
            if match:
                break
        else:
            return None
        if match[1]:
            joined[a["person_id"]] = (match[1][0].upper() + match[1][1:]).removesuffix(", ")
        left.remove(a)
        rest = rest[match.end() :]
    return None if rest else joined


# "Everyone except Pat Lee": what the chair typed names who was NOT there (#566).
_EVERYONE_BUT = re.compile(
    r"^(?P<all>(?i:everyone|everybody|all|every (?:board )?(?:member|director)"
    r"|(?:the )?(?:(?:full|entire|whole) )?board)\b[^.;]{0,80}?),?"
    # "Everyone present, but Sam Roe joined by phone" excepts nobody.
    r"(?i:\s+(?:except(?:ing)?(?: for)?|excluding|other than|apart from"
    r"|with the exception of)|(?<!,)\s+but)\b:?\s*"
    # "Everyone, except that Sam Roe left at 8" excepts nobody either.
    r"(?!\s*that\b)"
    # To the end of the sentence or to words about somebody else (", with Sam Roe
    # presiding"), past the period of an initial, a title or "Jr." but not of "8 P.M.".
    r"(?P<named>(?:(?!,?\s+(?:with(?=\s+[A-Z])|while|and that)\b)(?:[^.;]"
    r"|(?<=\b[A-Z])(?<!\b[AP]\.M)\.|(?<=\b(?:Dr|Mr|Ms))\.|(?<=\bMrs)\."
    r"|(?<=\b(?:Jr|Sr))\.(?=\s*[a-z,(])))*)"
    r"(?P<rest>.*)$",
    re.S,
)


_IN_BRACKETS = re.compile(r"\([^)]*\)?")

# Words that mean the whole board, not "all officers".
_WHOLE_BOARD = re.compile(
    r"^(?:every(?:one|body)|every (?:board )?(?:member|director)|(?:the )?(?:\w+ )?board"
    r"|all(?!.*\b(?:officers|committee|owners)\b))\b",
    re.I,
)


_WAY = r"in[ -]person|in the room|online|remotely|by (?:phone|telephone|video|zoom)"


# The bracket after a name that says how they were there: "(by phone)", "(joined by phone,
# 7:01 PM)", "(not in person, but online)"; not "(could not join by phone)" or "(excused by phone)".
_THERE_BY = re.compile(
    r"\(\s*(?:(?:who|he|she|they)\s+)?(?:(?:joined|attended|participated|took part|present)\s+)?"
    rf"(?:not in[ -]person,?\s+but\s+)?({_WAY})\b"
    r"(?![^()]*\b(?:absent|excused|regrets|unable|failed|could not)\b)[^()]*\)\s*$",
    re.I,
)


def _another_way(match) -> bool:
    """ "Everyone in person except Pat Lee (by phone)": Pat Lee was there too (#590)."""
    way = re.search(rf"\b(?:{_WAY})\b", match["all"], re.I)
    if way is None:
        return False
    # Each of them has another way in brackets after the name.
    said = re.sub(r",?\s+and\s+|,\s*(?![^()]*\))", "|", match["named"].strip().rstrip("."))
    parts = [p for p in said.split("|") if p.strip()]
    others = [_THERE_BY.search(p) for p in parts]
    return bool(parts) and all(o and o[1].lower() != way[0].lower() for o in others)


def _said_of(line: str, there: bool) -> list[tuple[str, bool]]:
    """The parts of an attendance line, each with whether it says present (True) or absent."""
    said = line[len(_PRESENT if there else _ABSENT) :].strip()
    match = _EVERYONE_BUT.match(said)
    if match is None:
        return [(line, there)]
    if _another_way(match):  # they were there, only not in the same way
        return [(line, there)]
    # What stands in brackets is about how or why: "(Sam Roe joined by phone)" excepts nobody.
    aside = " ".join(_IN_BRACKETS.findall(match["named"]))
    named = _IN_BRACKETS.sub(" ", match["named"])
    return [(named, not there), (f"{match['all']}. {aside} {match['rest']}", there)]


def _left_out(line: str, there: bool, attendance: list[dict], names, text: str) -> bool:
    """Whether "everyone except Pat Lee" leaves unsaid that somebody else was not there
    either: one the table has on the other side, whom no line of that side names."""
    match = _EVERYONE_BUT.match(line[len(_PRESENT if there else _ABSENT) :].strip())
    if match is None or not _WHOLE_BOARD.match(match["all"]):
        return False
    if _another_way(match):  # it says the whole board was there
        other = _ABSENT if there else _PRESENT
        said = [x for x in text.splitlines() if x.startswith(other)]
        named = {pk for x in said for n in _names_in(x, names) for pk in names[n]}
        return any(a["present"] is not there and a["person_id"] not in named for a in attendance)
    excepted = _said_of(line, there)[0][0]
    if not _names_in(excepted, names):  # "all but one member": it doesn't say who
        return False
    other = _ABSENT if there else _PRESENT
    said = [excepted, *(x for x in text.splitlines() if x.startswith(other))]
    named = {pk for part in said for n in _names_in(part, names) for pk in names[n]}
    return any(a["present"] is not there and a["person_id"] not in named for a in attendance)


def _check_text(text: str, attendance: list[dict]) -> tuple[str, dict[int, str]]:
    """The minutes' text without the board attendance lines the table
    replaces, and how each person joined as those lines give it. Refused when
    a line says otherwise of someone. A line that says anything more (the
    chair can edit it) stays in the text word for word."""
    names = _known_names(attendance)
    kept, joined = [], {}
    for line in text.splitlines():
        there = True if line.startswith(_PRESENT) else False if line.startswith(_ABSENT) else None
        if there is None:
            kept.append(line)
            continue
        same = [a for a in attendance if a["present"] is there]
        for part, where in _said_of(line, there):
            on_it = [a for a in attendance if a["present"] is where]
            ids = {a["person_id"] for a in on_it}
            if any(not names[n] & ids for n in _names_in(part, names)):
                raise CopyError(
                    "The approved minutes list different people as "
                    f"{'present' if where else 'absent'}. Match the minutes, or correct them "
                    "with a new version that the board approves."
                )
            name = _other_office(part, on_it, names)
            if name:
                raise CopyError(
                    f"The approved minutes give {name} another office. Match the minutes, or "
                    "correct them with a new version that the board approves."
                )
        if _left_out(line, there, attendance, names, text):
            raise CopyError(
                f"The approved minutes say everyone was {'present' if there else 'absent'} "
                "except the members they name. Match the minutes, or correct them with a new "
                "version that the board approves."
            )
        how = _only_attendance(line[len(_PRESENT if there else _ABSENT) :], same, names)
        if how is None:
            kept.append(line)
        else:
            joined |= how
    return "\n".join(kept), joined


# --- How the board approved them ----------------------------------------------------------------


def _decision(meeting, approval):
    """The agenda decision this approval came from, or None."""
    from governance import live_minutes, minutes_item

    decision = minutes_item._decision_for(meeting)
    if decision is not None and approval.note in (
        live_minutes._at_meeting_words(decision),
        live_minutes._at_meeting_words(decision, planned=True),
    ):
        return decision
    return None


def _decided_on(decision, approval) -> datetime.date:
    """The day of ``decision`` as the approval's own words have it: one that names the
    planned day, from before the held day was used, keeps it, and so do the copies signed
    from it and Verify. A vote taken live always counted for the day it was taken."""
    from governance import live_minutes
    from governance.models import LiveBallot

    live = LiveBallot.objects.unscoped("certified minutes: a live vote").filter(decision=decision)
    if approval.note != live_minutes._at_meeting_words(decision) and not live.exists():
        planned = timezone.localdate(decision.meeting.starts_at)
        return min(timezone.localdate(decision.result.decided_at), planned)
    return vote_record.facts(decision.result).decided_on


def approved_on(meeting, approval) -> datetime.date:
    """The day the board approved them: a vote typed in later counts for the
    day of its meeting, as on its vote record."""
    decision = _decision(meeting, approval)
    if decision is None:
        return approval.approved_on
    return _decided_on(decision, approval)


def approval_facts(meeting, approval) -> Approval:
    minutes = from_text(meeting, approval)
    if minutes is not None and approval.note == OWN_DEVICE_NOTE:
        return _own_devices(minutes, approval)
    decision = _decision(meeting, approval)
    if decision is not None:
        f = vote_record.facts(decision.result)
        words = f"{approval.note} {f.disputes}".strip()
        on = f.decided_on  # the day the offices below are of, planned or not (#771)
        return Approval(
            words,
            (
                "Name",
                f"Office on {on:%b} {on.day}, {on.year}",
                "Vote",
            ),
            [(v.name, v.office, v.vote) for v in f.votes],
        )
    words = f"Approved by the board on {_day(approval.approved_on)}."
    if approval.note:
        words += f" {approval.note.rstrip('.')}."
    if approval.recorded_by_id:
        with system_access("certified minutes: who recorded the approval"):
            person = capacity.person_of(approval.recorded_by)
            on = timezone.localdate(approval.recorded_at)
            name = vote_record._name_at(person, approval.recorded_at)
            if name:
                words += (
                    f" Recorded in the portal by {name}, {vote_record._office_on(person, on)}, "
                    f"on {_day(on)}."
                )
    return Approval(words)


def _own_devices(minutes, approval) -> Approval:
    from community.models import BoardSeat

    with system_access("certified minutes: who approved them"):
        serving = set(
            BoardSeat.objects.active(approval.approved_on).values_list("person_id", flat=True)
        )
        rows = [
            (
                vote_record._name_at(a.person, a.approved_at),
                vote_record._office_on(a.person, timezone.localdate(a.approved_at)),
                vote_record.when_words(a.approved_at),
            )
            for a in LiveMinutesApproval.objects.unscoped("certified minutes: approvals")
            .filter(minutes=minutes, sha256=minutes.sha256, person_id__in=serving)
            .select_related("person")
            .order_by("approved_at", "pk")
        ]
    return Approval(
        f"Approved by the board on {_day(approval.approved_on)}: {len(rows)} of {len(serving)} "
        "serving board members. Each approved the final text in the portal, signed in to their "
        "own account.",
        ("Name", "Office", "Approved"),
        rows,
    )


# --- The PDF --------------------------------------------------------------------------------------


def certificate_words(office: str, *, attached: bool, day: datetime.date) -> str:
    what = "attached minutes" if attached else "minutes above"
    return (
        f"I am the {office} of {capacity.association_name()}. I certify that the {what} are a true "
        f"and complete copy of the minutes of the meeting held on {_day(day)}, as approved by the "
        "board, that they have not been changed since, and that each person listed held the "
        "office shown on the day of the meeting."
    )


def _table(head, rows, cols) -> list:
    out = [("rowhead", pdf.grid(head, cols))]
    for r in rows:
        out += [("row", line) for line in _wrapped(r, cols)]
    return out


def _wrapped(row, cols) -> list[str]:
    """The row's lines, with a long name or office wrapped, never cut short."""
    cells = [
        textwrap.wrap(cell, width) if width is not pdf.FLEX and cell else [cell]
        for cell, (width, _align) in zip(row, cols, strict=True)
    ]
    out = pdf.grid_rows([c[0] for c in cells], cols)
    for n in range(1, max(len(c) for c in cells)):
        more = pdf.grid([c[n] if n < len(c) else "" for c in cells], cols)
        if n < len(out):  # beside the last column's own next line
            out[n] = "".join(
                a if a != " " else b for a, b in zip_longest(out[n], more, fillvalue=" ")
            )
        else:
            out.append(more)
    return out


# Name, office, attendance, how they joined.
TABLE_COLS = [(24, "<"), (26, "<"), (10, "<"), (pdf.FLEX, "<")]


def _attendance(attendance: list[dict]) -> list:
    shown = any(a["joined"] for a in attendance)
    return [
        ("subheading", "Board members and the office each held on the day of the meeting"),
        *_table(
            ("Name", "Office", "Attendance", "How they joined" if shown else ""),
            [
                (
                    a["name"],
                    a["office"],
                    "Present" if a["present"] else "Absent",
                    a["joined"],
                )
                for a in attendance
            ],
            TABLE_COLS,
        ),
    ]


def _body(text: str) -> list:
    """The approved text word for word; each item's title as a heading."""
    out, fresh = [], True
    for line in text.splitlines():
        if not line.strip():
            if not fresh:
                out.append(("gap", ""))
            fresh = True
            continue
        style = "subheading" if fresh and _ITEM.match(line) else "normal"
        out.append((style, pdf.plain(line)))
        fresh = False
    return out


def render(
    meeting,
    approval,
    attendance: list[dict],
    *,
    ref: str,
    signer: str,
    office: str,
    fresh: bool,
    at,
) -> bytes:
    """The copy as PDF bytes: the whole minutes, or the cover page of a file."""
    from community.models import CommunityProfile, Office

    minutes = from_text(meeting, approval)
    day = _meeting_day(meeting)
    verify = f"{pdf.portal_address()}/verify/"
    public = vote_record.verify_on()
    footer = (f"Certified minutes {ref}", *((f"Check it at {verify}",) if public else ()))
    facts = approval_facts(meeting, approval)
    p = [*pdf.letterhead(CommunityProfile.get().legal_name or None, footer=footer)]
    if minutes is not None:
        from governance.live_minutes import undraft

        body, joined = _check_text(undraft(minutes.text), attendance)
        attendance = [{**a, "joined": joined.get(a["person_id"], a["joined"])} for a in attendance]
        title, _sep, text = body.partition("\n")
        p.append(("title", pdf.plain(title)))
    else:
        title, text = "Approved minutes", ""
        when = f"{day:%A}, {_day(day)}"
        p += [("title", title), ("heading", pdf.plain(f"{meeting.title}, {when}"))]
    p.append(("normal", f"**Approved by the board** on {_day(approved_on(meeting, approval))}."))
    if minutes is None:
        p.append(("normal", "The minutes follow this page exactly as the board approved them."))
    p += [("gap", ""), *_attendance(attendance)]
    if minutes is not None:
        p += [("gap", ""), *_body(text.strip())]
    elif meeting.kind == MeetingKind.BOARD:
        members = [a for a in attendance if a.get("seat", True)]
        present, of = sum(a["present"] for a in members), len(members)
        need = of // 2 + 1
        p += [
            ("gap", ""),
            (
                "normal",
                f"Quorum: {present} of {of} serving board members present, {need} needed: "
                f"{'met' if present >= need else 'not met'}.",
            ),
        ]
    p += [
        ("gap", ""),
        ("keep", ""),
        ("subheading", "Approval of these minutes"),
        ("normal", pdf.plain(facts.words)),
    ]
    if facts.rows:
        cols = [(24, "<"), (26, "<"), (pdf.FLEX, "<")]
        p += [("gap", ""), *_table(facts.head, facts.rows, cols)]
    p.append(("keep_end", ""))
    if minutes is None:
        v = approval.version
        p += [
            ("gap", ""),
            ("subheading", "The attached file"),
            (
                "normal",
                pdf.plain(
                    f"{v.original_filename}, added to the portal on "
                    f"{_day(timezone.localdate(v.uploaded_at))}."
                ),
            ),
            ("small", f"SHA-256 {v.sha256}"),
        ]
    secretary = Office.SECRETARY.label in office
    signed = "Signed in the portal" + (
        " after a fresh passkey or authenticator check" if fresh else ""
    )
    p += [
        ("gap", ""),
        ("keep", ""),
        ("subheading", "Secretary's certificate" if secretary else "Officer's certificate"),
        ("normal", pdf.plain(certificate_words(office, attached=minutes is None, day=day))),
        ("gap", ""),
        ("normal", f"**/s/ {pdf.plain(signer)}**, {pdf.plain(office)}"),
        ("small", f"{signed}, {vote_record.when_words(at)}"),
        ("keep_end", ""),
    ]
    if public:
        p += [
            ("gap", ""),
            (
                "small",
                f"To check that this copy is genuine and unchanged, upload it at {verify}. "
                f"Entering the code {ref} there shows what the portal recorded.",
            ),
        ]
    name = pdf.plain(f"Certified minutes: {meeting.title}, {_day(day)}")[:200]
    data = pdf.fit_one_page(p, title=name)
    if _pages(data) > 1:
        data = pdf.render(p, title=name)  # longer than a page: the usual size
    return data if minutes is not None else _with_file(data, approval.version, name)


def _pages(data: bytes) -> int:
    from documents import esign_pdf

    return esign_pdf.page_count(data)


def _with_file(cover: bytes, version, title: str) -> bytes:
    """The cover, then the approved file's own pages, unchanged."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject

    from documents import esign_pdf

    try:
        with version.file.open("rb") as fh:
            original = fh.read()
    except Exception as exc:  # the file store is away, or the file is gone
        raise CopyError(
            "The minutes file can't be read right now. Try again in a few minutes."
        ) from exc
    if hashlib.sha256(original).hexdigest() != version.sha256:
        raise CopyError("The stored minutes don't match their fingerprint: tell the sysadmin.")
    try:
        esign_pdf.page_count(original, limit=esign_pdf.MAX_PAGES)  # nothing is added to sign
        writer = PdfWriter()
        for blob in (cover, original):
            reader = PdfReader(io.BytesIO(blob), strict=False)
            for page in reader.pages:
                writer.add_page(page)
            layers = reader.root_object.get("/OCProperties")
            if layers is not None:  # what the file switches off stays off in the copy
                writer.root_object[NameObject("/OCProperties")] = layers.clone(writer)
        writer.add_metadata({"/Title": pdf.safe_text(title)})
        out = io.BytesIO()
        writer.write(out)
    except esign_pdf.PdfProblem as exc:
        raise CopyError(f"The minutes can't be copied. {exc}") from exc
    except Exception as exc:
        raise CopyError("The minutes file could not be read as a PDF.") from exc
    return out.getvalue()


# --- Signing and keeping ------------------------------------------------------------------------


def latest(approval) -> CertifiedMinutes | None:
    if approval is None:
        return None
    return CertifiedMinutes.objects.filter(approval=approval).order_by("-pk").first()


def document_ids():
    """The copies' library documents: never offered as a meeting's minutes."""
    return CertifiedMinutes.objects.values("document_id")


def certify(
    meeting,
    *,
    answers: dict,
    approval_id: int | None,
    replaces: int | None = None,
    listed: str = "",
    actor,
    request=None,
):
    """The Secretary signs the copy. ``approval_id``: the approved minutes the
    page showed, so minutes corrected meanwhile are read first. ``replaces``:
    the copy it showed (a correction), so a second press never makes another.
    ``listed``: the people and offices it showed (``shown``)."""
    from core import fresh_mfa
    from documents import services as documents
    from documents.models import Category, Visibility
    from governance import agenda

    policy.require(actor, "minutes.adopt", request=request)
    if not may_sign(actor):
        raise CopyError("Only the Secretary signs the certified copy.")
    with transaction.atomic():
        lock(Meeting, meeting.pk)
        meeting.refresh_from_db()
        _hold_minutes(meeting)
        why = refusal(meeting)
        if why:
            raise CopyError(why)
        approval = approval_of(meeting)
        if approval.pk != approval_id:
            raise CopyError(
                "The minutes were corrected after you opened this page. Read them again first."
            )
        earlier = latest(approval)
        if (earlier.pk if earlier else None) != replaces:
            raise CopyError("A certified copy was signed after you opened this page.")
        if listed != shown(rows_for(meeting)):
            raise CopyError(
                "The board's names or offices changed after you opened this page. Check them again."
            )
        attendance = confirmed(meeting, answers)
        now = timezone.now()
        with system_access("certified minutes: the signer"):
            person = capacity.person_of(actor)
            office = vote_record._office_on(person, timezone.localdate(now))
        ref = "M-" + "".join(secrets.choice(vote_record.REF_ALPHABET) for _ in range(10))
        fresh = bool(request is not None and fresh_mfa.fresh_type(request))
        data = render(
            meeting,
            approval,
            attendance,
            ref=ref,
            signer=person.display_name,
            office=office,
            fresh=fresh,
            at=now,
        )
        try:
            document = documents.create_document(
                title=f"Certified minutes {ref}: {meeting.title}, {_day(_meeting_day(meeting))}"[
                    :200
                ],
                category=Category.MINUTES,
                visibility=Visibility.BOARD,
                folder=agenda._folder(FOLDER, Visibility.BOARD),
                file=SimpleUploadedFile(f"{ref}.pdf", data, content_type="application/pdf"),
                dated_on=_meeting_day(meeting),
                description="A copy of approved minutes certified for someone outside the board.",
                actor=SYSTEM,
                request=request,
            )
        except (documents.DocumentError, agenda.AgendaError) as exc:
            raise CopyError(str(exc)) from exc
        copy = CertifiedMinutes.objects.create(
            approval=approval,
            ref=ref,
            document=document,
            version=document.versions.order_by("-number").first(),
            sha256=hashlib.sha256(data).hexdigest(),
            attendance=attendance,
            signer_name=person.display_name,
            signer_office=office,
            fresh_check=fresh,
            signed_by=actor,
            signed_at=now,
        )
        record_event(
            "meeting.minutes_certified",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk, "copy_id": copy.pk},
        )
    return copy


def _hold_minutes(meeting) -> None:
    """Until the copy is kept, nobody moves the approved minutes to another folder (which
    could make them board only) or gives them a new version (#571)."""
    from documents.models import Document

    approval = approval_of(meeting)
    if approval is not None:
        with system_access("certified minutes: the approved minutes stay as they are"):
            list(
                Document.objects.select_for_update()
                .filter(pk=approval.document_id)
                .values_list("pk", flat=True)
            )


def ready(copy) -> bool:
    """The kept file can be downloaded (it passed the malware scan)."""
    from documents import services as documents

    return documents.downloadable(copy.version)


def standing_file(approval) -> CertifiedMinutes | None:
    """The copy to hand out now: the newest, or while its file still waits for the malware
    scan the one before it, which stays valid until then (#606)."""
    from documents import services as documents

    for copy in CertifiedMinutes.objects.filter(approval=approval).order_by("-pk")[:20]:
        if ready(copy):
            return copy
        if documents.disposed(copy.version):
            return None  # never an older one in its place
    return None


# --- Verify --------------------------------------------------------------------------------------


def _found(**by) -> CertifiedMinutes | None:
    return (
        CertifiedMinutes.objects.filter(**by)
        .select_related("approval", "approval__meeting")
        .first()
    )


def by_hash(digest: str) -> CertifiedMinutes | None:
    return _found(sha256=digest)


def by_code(code: str) -> CertifiedMinutes | None:
    code = vote_record.normalize(code)
    return _found(ref=code) if REF_RE.match(code) else None


def title_of(copy) -> str:
    meeting = copy.approval.meeting
    return f"Certified minutes: {meeting.title}, {_day(_meeting_day(meeting))}"


def status_words(copy) -> str:
    """The approval, who certified the copy, and whether it still stands."""
    from documents import services as documents
    from governance import live_meeting as live

    words = (
        f"Approved by the board on {_day(approved_on(copy.approval.meeting, copy.approval))}. "
        f"Certified by "
        f"{copy.signer_name}, {copy.signer_office}, on "
        f"{_day(timezone.localdate(copy.signed_at))}."
    )
    later = list(
        CertifiedMinutes.objects.filter(approval=copy.approval, pk__gt=copy.pk).select_related(
            "version"
        )
    )
    if later:
        words += (
            " Replaced since by a corrected copy: ask the board for it."
            # Also while a second correction waits for its scan (#622).
            if any(ready(c) or documents.disposed(c.version) for c in later)
            else " A corrected copy was signed since and is not ready yet: ask the board."
        )
    now = approval_of(copy.approval.meeting)
    if now is None or now.pk != copy.approval_id:
        words += " The minutes were corrected after this copy was made: ask the board."
    if not _open_to_owners(copy.approval):
        words += " Ask the board before relying on this copy."
    # Never a word of a private item, not even that one of its votes is disputed (#572).
    open_votes = live.open_disputes(copy.approval.meeting)
    if open_votes.exclude(vote__decision__item__private=True).exists():
        words += " A vote at this meeting is disputed: ask the board."
    return words


def attendance_words(copy) -> list[tuple[str, str, str]]:
    return [
        (a["name"], a["office"], "Present" if a["present"] else "Absent") for a in copy.attendance
    ]
