"""The portal prepares each board meeting (D-MEETING-PREP, owner 2026-12-24). Off until
the board turns it on (``operations.standing``).

The board confirms the year's calendar once. From then on, a set number of days before
each scheduled board meeting, the portal each morning (``run``):

* puts the items waiting for the board on that meeting. One a person took off stays
  off (``agenda.TAKEN_OFF``), unless that meeting was canceled. Not a draft budget
  (sending it freezes it), an owner's topic nobody accepted yet, one being discussed
  offline, or one that can't be sent as it is;
* drafts the notice to owners, early enough for the notice rule. A board member still
  approves and sends it. Not while the automation "notices" sends them itself;
* builds the board packet with the previous meeting's draft minutes, and builds it
  again when the agenda or the minutes changed. Never over a packet a person built.

What is missing (``missing``) shows in My items and on the meeting's Packet step. The
board decides every item, votes and writes its minutes as before. Annual, special,
committee and executive meetings are left alone: the law says what their notice holds,
or the matter is confidential.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging

from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from community.rules import rule
from core.policy import SYSTEM
from core.scoping import system_access
from governance import agenda, agenda_sources, packets
from governance.models import (
    AgendaItem,
    AgendaState,
    Meeting,
    MeetingKind,
    MeetingPacket,
    MeetingStatus,
    PacketVariant,
)
from governance.models_agenda import TOPIC_OPEN_STATES
from operations import standing, standing_acts
from operations.standing_specs import MEETINGS, NOTICES

APPROVE_DAYS = 7  # for a board member to approve the notice before the last day to mail it
# Sending these freezes a draft people may still be changing: a person sends them.
NOT_BY_ITSELF = ("budget",)
DUE_DAYS = 45  # an item due this soon after the meeting belongs on it
MOST_DAYS = 60
log = logging.getLogger(__name__)


def check_limits(limits: dict) -> None:
    if limits["days_ahead"] > MOST_DAYS:
        raise standing.StandingError(f"Enter {MOST_DAYS} days or fewer.")


WAITING = (AgendaState.PROPOSED, AgendaState.LAPSED, AgendaState.FAILED)


# --- When ---------------------------------------------------------------------------------


def _upcoming(days: int, now: datetime.datetime) -> list[Meeting]:
    """The scheduled board meetings that start within ``days`` days (community dates)."""
    last = timezone.localdate(now) + datetime.timedelta(days=days)
    rows = Meeting.objects.filter(
        kind=MeetingKind.BOARD, status=MeetingStatus.SCHEDULED, starts_at__gt=now
    ).order_by("starts_at", "pk")
    return [m for m in rows if timezone.localdate(m.starts_at) <= last]


def _notices() -> standing.State | None:
    """The automation that drafts and sends the notices, while it is on."""
    return standing.in_force(NOTICES)


def _sent_for_us(meeting: Meeting) -> bool:
    """That automation looks after this meeting's notice: not of one the manager called."""
    from comms import notice_auto

    return _notices() is not None and notice_auto.called_by_board(meeting)


def days_ahead(st: standing.State) -> int:
    """The board's number; a day more than the notices' when they go by themselves, so
    the agenda stands before owners are told."""
    ours = st.limits["days_ahead"]
    theirs = _notices()
    return max(ours, theirs.limits.get("days_ahead", 0) + 1) if theirs is not None else ours


def _notice_days(st: standing.State) -> int:
    """How long before a meeting its notice is drafted."""
    return max(st.limits["days_ahead"], int(rule("meeting.owner_notice_days") or 0) + APPROVE_DAYS)


# --- The agenda ---------------------------------------------------------------------------


def _belongs(item: AgendaItem, meeting: Meeting) -> bool:
    """An item somebody put on the Board agenda, one waiting for the board's decision,
    or one of the governance calendar that is due soon."""
    if item.due_on is not None:
        last = timezone.localdate(meeting.starts_at) + datetime.timedelta(days=DUE_DAYS)
        return item.due_on <= last
    from_calendar = item.source_key.startswith("govcal:")
    return bool(item.created_by_id or (item.source_key and not from_calendar))


def _refusal(item: AgendaItem) -> str:
    """Why it can't go on a meeting as it is, or ""."""
    try:
        agenda.refuse_owner_vote_words(agenda.draft_motion(item))
        agenda.refuse_blanks(agenda.draft_motion(item))
    except agenda.AgendaError as exc:
        return str(exc)
    reason = agenda_sources.blocked_reason(item)
    if reason:
        return reason
    moved = agenda.words_to_check(item) or agenda.figures_to_check(item)
    return agenda.OWN_WORDS_MOVED if moved else ""


def _waiting(meeting: Meeting) -> list[AgendaItem]:
    """The items to put on it, those that can't go as they are included. One not adopted
    by written consent goes on too; one voted down at a meeting keeps that meeting."""
    rows = AgendaItem.objects.unscoped("meeting preparation: items waiting for a meeting").filter(
        state__in=WAITING, meeting__isnull=True, offline=False
    )
    rows = rows.exclude(kind=agenda.PROCEDURAL_KIND)  # a line of one meeting's own agenda
    out = []
    for item in rows.exclude(source_key__in=NOT_BY_ITSELF).order_by("due_on", "pk"):
        topic = agenda.topic_request_for_item(item)
        if topic is not None and topic.state in TOPIC_OPEN_STATES:
            continue  # accepting an owner's topic is the board's, and tells the owner
        if item.outcome_note != agenda.TAKEN_OFF and _belongs(item, meeting):
            out.append(item)
    return out


def _fill(meeting: Meeting, st: standing.State) -> int:
    put = 0
    for item in _waiting(meeting):
        if _refusal(item):
            continue
        try:
            with transaction.atomic():
                if standing_acts.record(st, f"item:{item.pk}:{meeting.pk}", meeting=meeting.pk):
                    agenda.send(item, path="meeting", meeting=meeting, actor=SYSTEM)
                    put += 1
        except ValueError:  # decided or changed meanwhile; ``missing`` says what is wrong
            continue
    return put


# --- The notice ---------------------------------------------------------------------------


def _draft_notice(meeting: Meeting, st: standing.State) -> bool:
    """Once a meeting: a draft a person withdrew isn't written again."""
    from governance import services

    if meeting.notice_sent_at or services.notice_status(meeting) is not None:
        return False
    try:
        with transaction.atomic():
            if not standing_acts.record(st, f"notice:{meeting.pk}"):
                return False
            services.draft_notice(meeting, actor=SYSTEM)
    except services.GovernanceError:
        return False
    return True


# --- The packet ---------------------------------------------------------------------------


def _latest_packet(meeting: Meeting) -> MeetingPacket | None:
    return MeetingPacket.objects.filter(meeting=meeting, variant=PacketVariant.BOARD).first()


def _scan(version) -> tuple:
    from documents.services import downloadable

    latest = version.scans.first()
    return downloadable(version), latest.result if latest else ""


def _mark(meeting: Meeting, minutes, documents) -> str:
    """What the packet is made of, for whether to build it again: the agenda with the
    figures behind it, its papers, its requests' own files, the minutes, and whether each
    passed the scan. Not
    the day's balances, which move every day."""
    from ledger import money

    closed = money.latest_closed_statements(timezone.localdate())
    parts = [
        meeting.title,
        meeting.starts_at.isoformat(),
        meeting.location,
        meeting.agenda,
        (minutes.current_version_id, *_scan(minutes.current_version)) if minutes else None,
        sorted((d.pk, d.current_version_id, *_scan(d.current_version)) for d in documents),
        closed["period"]["label"] if closed else "",
        [
            [i.pk, i.title, i.description, i.motion_text, i.private, agenda.figures_mark(i)]
            for i in agenda.meeting_items(meeting)
        ],
        packets.item_file_ids(meeting),
    ]
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:32]


def _draft_minutes(meeting: Meeting):
    """The previous meeting's own minutes while they wait for approval, or None: a person
    says whose minutes any other document is. Those sent from the live meeting for the next
    one are kept on ``LiveMinutes`` until they are published."""
    from governance.models import LiveMinutes, MinutesMode
    from governance.services import minutes_approval

    held = packets.previous_meeting(meeting)
    if held is None or minutes_approval(held) is not None:
        return None
    live = LiveMinutes.objects.filter(meeting=held, mode=MinutesMode.NEXT).first()
    pk = held.minutes_document_id or (live.document_id if live else None)
    return packets.minutes_choices(SYSTEM).filter(pk=pk).first() if pk else None


def _build(meeting: Meeting, st: standing.State) -> bool:
    latest = _latest_packet(meeting)
    if latest is not None and latest.built_by_id is not None:
        return False  # a person's packet stays theirs
    minutes = _draft_minutes(meeting)
    ids = packets.agenda_document_ids(meeting, owners=False)
    documents = packets.attachment_choices(SYSTEM, PacketVariant.BOARD).filter(pk__in=ids)
    mark = _mark(meeting, minutes, documents)
    before = standing_acts.latest(MEETINGS, f"packet:{meeting.pk}:")
    if latest is not None and before is not None and before.detail.get("mark") == mark:
        return False
    try:
        with transaction.atomic():
            # Again under the lock a build takes: a person's packet may be done meanwhile.
            Meeting.objects.select_for_update().filter(pk=meeting.pk).exists()
            latest = _latest_packet(meeting)
            if latest is not None and latest.built_by_id is not None:
                return False
            packet = packets.build_packet(
                meeting,
                variant=PacketVariant.BOARD,
                minutes_id=minutes.pk if minutes else None,
                actor=SYSTEM,
            )
            if not standing_acts.record(st, f"packet:{meeting.pk}:{packet.pk}", mark=mark):
                transaction.set_rollback(True)  # turned off or changed while it was built
                return False
    except packets.PacketError as exc:
        cache.set(_failed_key(meeting), str(exc)[:200], 2 * 24 * 60 * 60)
        return False
    cache.delete(_failed_key(meeting))
    return True


def _failed_key(meeting: Meeting) -> str:
    """Where the reason stands why the last packet couldn't be built."""
    return f"meeting-prep-packet:{meeting.pk}"


# --- Each morning -------------------------------------------------------------------------


def run(now: datetime.datetime | None = None) -> dict:
    """Prepare what is due; how many items, notices and packets."""
    done = {"items": 0, "notices": 0, "packets": 0}
    st = standing.in_force(MEETINGS)
    if st is None:
        return done
    now = now or timezone.now()
    with system_access("meeting preparation"):
        agenda.sync_sources()
        near = _upcoming(days_ahead(st), now)
        for meeting in near[:1]:  # what waits goes on the next meeting, not the one after
            done["items"] += _try(_fill, meeting, st)
        for meeting in _upcoming(_notice_days(st), now):
            if not _sent_for_us(meeting):
                done["notices"] += _try(_draft_notice, meeting, st)
        for meeting in near:  # last: it needs the file store
            done["packets"] += _try(_build, meeting, st)
    return done


def _try(step, meeting: Meeting, st: standing.State) -> int:
    """One step for one meeting: what goes wrong in it stops nothing else."""
    try:
        return int(step(meeting, st))
    except Exception as exc:
        log.warning(
            "meeting prep: %s, meeting %s: %s", step.__name__, meeting.pk, type(exc).__name__
        )
        if step is _build:
            cache.set(_failed_key(meeting), "it couldn't be built this morning", 2 * 24 * 60 * 60)
        return 0


# --- What people see ----------------------------------------------------------------------


def _minutes_missing(meeting: Meeting) -> str:
    from governance.models import LiveMinutes
    from governance.services import minutes_approval

    previous = packets.previous_meeting(meeting)
    if previous is None or minutes_approval(previous) is not None or previous.minutes_document_id:
        return ""
    if LiveMinutes.objects.filter(meeting=previous).exclude(mode="").exists():
        return ""  # written at the live meeting and already sent for approval
    when = timezone.localtime(previous.starts_at)
    return f"The minutes of the {when:%B} {when.day} meeting"


def _notice_missing(meeting: Meeting) -> str:
    from governance import services

    st = on()
    if st is None or _sent_for_us(meeting) or meeting.notice_sent_at:
        return ""
    late = timezone.localdate() + datetime.timedelta(days=_notice_days(st))
    if timezone.localdate(meeting.starts_at) > late:
        return ""
    notice = services.notice_status(meeting)
    if notice is not None:
        gone = notice["state"] == "cancelled"
        return "The notice to owners: its draft was canceled, so write a new one" if gone else ""
    return "The notice to owners: there is no draft yet"


def missing(meeting: Meeting) -> list[str]:
    """The papers and answers this meeting still lacks, in plain words. Titles of private
    items are left out: the list also goes in My items."""
    out = [w for w in (_minutes_missing(meeting), _notice_missing(meeting)) if w]
    with system_access("meeting preparation: what is missing"):
        rows = [
            i
            for i in [*agenda.meeting_items(meeting), *_waiting(meeting)]
            if i.state in (*WAITING, AgendaState.SENT)
        ]
        left = AgendaItem.objects.unscoped("meeting preparation: left on a canceled meeting")
        stuck = left.filter(
            state__in=(AgendaState.PROPOSED, AgendaState.SENT),
            meeting__status=MeetingStatus.CANCELLED,
        )
        # Its procedural lines and the minutes before it belong to that meeting alone.
        stuck = stuck.exclude(kind__in=(agenda.MINUTES_KIND, agenda.PROCEDURAL_KIND)).count()
        private = 0
        for item in rows:
            why = _refusal(item)
            if not why:
                continue
            if item.private:
                private += 1
            else:
                out.append(f"{item.title}: {why}")
    if stuck:
        out.append(
            f"{stuck} item{'' if stuck == 1 else 's'} still on a canceled meeting: take "
            f"{'it' if stuck == 1 else 'them'} off its agenda"
        )
    if private:
        out.append(
            f"{private} private item{'' if private == 1 else 's'} that can't be decided yet: "
            "open the agenda"
        )
    return out


def on() -> standing.State | None:
    return standing.shown(MEETINGS)


def panel(meeting: Meeting) -> dict | None:
    """For the meeting's Packet step: what is missing, once the portal prepares it."""
    st = on()
    if st is None or meeting.kind != MeetingKind.BOARD:
        return None
    if meeting.status != MeetingStatus.SCHEDULED or timezone.now() >= meeting.starts_at:
        return None
    day = timezone.localdate(meeting.starts_at) - datetime.timedelta(days=days_ahead(st))
    if day > timezone.localdate():
        return {"on": day, "missing": []}
    found = missing(meeting)
    latest = _latest_packet(meeting)
    by_hand = latest is not None and latest.built_by_id is not None
    failed = "" if by_hand else cache.get(_failed_key(meeting), "")
    if failed:
        found.append(f"The packet: {failed}")
    elif latest is None:
        found.append("The packet: the portal builds it in the morning")
    return {"on": None, "missing": found, "by_hand": by_hand}


def my_items(user) -> list:
    """The next meeting's missing papers, for who can put them right."""
    from core.my_items import Item
    from core.policy import can

    if not can(user, "agenda.prepare"):
        return []
    st = on()
    if st is None:
        return []
    out = []
    for meeting in _upcoming(days_ahead(st), timezone.now())[:1]:
        found = missing(meeting)
        if not found:
            continue
        when = timezone.localtime(meeting.starts_at)
        more = f"; and {len(found) - 2} more" if len(found) > 2 else ""
        out.append(
            Item(
                "Meetings",
                f"Something is missing for the {when:%B} {when.day} board meeting",
                "; ".join(found[:2]) + more,
                reverse("meeting_detail", args=[meeting.pk]) + "?step=packet",
                "warning",
                due=timezone.localdate(meeting.starts_at),
            )
        )
    return out


def recent() -> list[tuple]:
    """What it did lately, for the page of automations."""
    rows = standing_acts.rows(MEETINGS, 8)
    ids = {int(r.key.split(":")[1]) for r in rows if not r.key.startswith("item:")}
    ids |= {r.detail.get("meeting") for r in rows if r.key.startswith("item:")}
    names = {}
    for m in Meeting.objects.filter(pk__in=ids - {None}):
        when = timezone.localtime(m.starts_at)
        names[m.pk] = f"{when:%B} {when.day}"
    out = []
    for r in rows:
        what, number = r.key.split(":")[:2]
        meeting = r.detail.get("meeting") if what == "item" else int(number)
        words, step = {
            "item": ("Put an item on the agenda of the {} meeting", "agenda"),
            "notice": ("Drafted the notice of the {} meeting", "notice"),
            "packet": ("Built the packet of the {} meeting", "packet"),
        }[what]
        out.append(
            (
                r.at,
                words.format(names.get(meeting, "")),
                reverse("meeting_detail", args=[meeting]) + f"?step={step}",
            )
        )
    return out
