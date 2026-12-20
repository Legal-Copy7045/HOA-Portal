"""Telling the board its packet is ready (0.90.0, D197).

A set number of days before a meeting (governing rule
``meeting.packet_notice_days``, with its citation; 0 switches it off; on the
setup wizard's meetings step), once the board packet is built, every serving
board member is told by their own choice of board email (at once, daily or
weekly digest, D133; the installed app's alert for those who get it at once).
Within two days of the meeting it is never held for a digest. Once per
meeting (``Meeting.packet_ready_notified_at``); a packet built later than the
day is announced when it is built (the task runs every 15 minutes). The
email names the meeting and links the meeting's Packet step; never an item,
a figure or an executive-session title.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core.scoping import system_access

RULE = "meeting.packet_notice_days"


def notice_days() -> int:
    return int(rule(RULE) or 0)


def notice_day(meeting) -> datetime.date | None:
    """The day the board is told, or None when the rule is off."""
    days = notice_days()
    if days <= 0:
        return None
    return timezone.localdate(meeting.starts_at) - datetime.timedelta(days=days)


def due_meetings(now: datetime.datetime | None = None) -> list:
    """Scheduled meetings that start later than now, whose notice day has
    come, with a board packet built and the board not told yet."""
    from governance.models import Meeting, MeetingPacket, MeetingStatus, PacketVariant

    days = notice_days()
    if days <= 0:
        return []
    now = now or timezone.now()
    horizon = now + datetime.timedelta(days=days + 1)
    with system_access("packet notice: meetings with a board packet"):
        built = MeetingPacket.objects.filter(variant=PacketVariant.BOARD).values("meeting_id")
        meetings = Meeting.objects.filter(
            status=MeetingStatus.SCHEDULED,
            starts_at__gt=now,
            starts_at__lte=horizon,
            packet_ready_notified_at__isnull=True,
            pk__in=built,
        ).order_by("starts_at", "pk")
        today = timezone.localdate(now)
        return [m for m in meetings if notice_day(m) is not None and notice_day(m) <= today]


def message(meeting) -> tuple[str, str, str]:
    """(subject, body, link): the meeting's title and time only."""
    when = timezone.localtime(meeting.starts_at)
    day = f"{when:%A, %B} {when.day}, {when.year} at {when:%-I:%M %p}"
    link = reverse("meeting_detail", args=[meeting.pk]) + "?step=packet"
    title = " ".join((meeting.title or "").split())[:120]
    subject = f"Board packet ready: {title} ({when:%b} {when.day})"
    body = (
        f"The board packet for {title} on {day} is ready.\n\n"
        "What to do: read it before the meeting. Each agenda item has its own section; the "
        "minutes of the previous meeting are there for approval.\n\n"
        f"Open the meeting's packet:\n{settings.PORTAL_BASE_URL}{link}\n"
    )
    return subject, body, link


def send_due(now: datetime.datetime | None = None) -> int:
    """Tell the board about every meeting due; returns how many meetings."""
    from comms.notify import send_update
    from governance import agenda
    from governance.models import Meeting

    sent = 0
    for meeting in due_meetings(now):
        with transaction.atomic():
            claimed = Meeting.objects.filter(
                pk=meeting.pk, packet_ready_notified_at__isnull=True
            ).update(packet_ready_notified_at=now or timezone.now())
            if not claimed:
                continue  # another worker told them
            people = agenda.serving_people()
            emails = [agenda._email(p) for p in people]
            subject, body, link = message(meeting)
            send_update(
                emails,
                subject=subject,
                body=body,
                link=link,
                board=True,
                due=timezone.localdate(meeting.starts_at),
                area="Meetings",
                buttons={f"{settings.PORTAL_BASE_URL}{link}": "Open the board packet"},
            )
            record_event(
                "meeting.packet_ready_sent",
                target=meeting,
                metadata={"recipients": len([e for e in emails if e]), "days": notice_days()},
            )
        sent += 1
    return sent
