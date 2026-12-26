"""The board's meeting workspace (WD-BOARD-022, WP-BOARD-020; owner 2026-12-03,
decision 3).

One page runs a meeting in Board Mode: a stage strip (Notice, Agenda, Packet,
Meeting, Minutes) showing what is done and what is next, and one section per
step holding what used to be four pages: the meeting page's board panel, the
board agenda for the meeting (``meeting_agenda``), the packet builder
(``meeting_packet``) and the notice. The old addresses redirect here
(``?step=agenda``, ``?step=packet``); their POSTs keep working.

Presentation only (D116): who may act is still decided by each service and
``core.policy``; a step shows its controls only to whoever may use them.
Owners (and anyone in Homeowner Mode, or with ``?view=owner``) see the public
meeting page: notice, public agenda, owner packet, approved minutes; never
board-only items or the executive session.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils import timezone

from core import policy

STEPS = ("notice", "agenda", "packet", "meeting", "minutes")
LABELS = {
    "notice": "Notice",
    "agenda": "Agenda",
    "packet": "Packet",
    "meeting": "Meeting",
    "minutes": "Minutes",
}
TOOL_ACTIONS = ("meeting.manage", "agenda.view", "meeting.packet_build")


def has_tools(user) -> bool:
    """Whether this person runs meetings (board and manager)."""
    return any(policy.can(user, a) for a in TOOL_ACTIONS)


def wanted(request) -> bool:
    """The workspace is drawn for whoever runs meetings, in Board Mode (or
    with no mode switch), unless they asked for the owners' view."""
    from core import navigation

    if not has_tools(request.user) or request.GET.get("view") == "owner":
        return False
    return navigation.current_mode(request) != navigation.HOME_MODE


def chosen_step(request) -> str:
    step = request.GET.get("step", "")
    return step if step in STEPS else ""


@dataclass
class Step:
    key: str
    label: str
    status: str  # done, current, future, skipped, outcome
    detail: str = ""

    @property
    def number(self) -> int:
        return STEPS.index(self.key) + 1


def _day(value) -> str:
    return f"{timezone.localtime(value):%b} {timezone.localtime(value).day}"


def steps(meeting, *, items: int, packets: dict, approval, publication) -> list[Step]:
    """Where the meeting is on its five steps. The first step not done (and
    not passed by) is current; a canceled meeting ends at Meeting."""
    from governance import agenda
    from governance.models import MeetingKind, MeetingStatus

    held = meeting.status == MeetingStatus.HELD
    cancelled = meeting.status == MeetingStatus.CANCELLED
    executive = meeting.kind == MeetingKind.EXECUTIVE
    out: list[Step] = []
    # 1. Notice
    if executive:
        out.append(Step("notice", "Notice", "skipped", "Not for executive sessions"))
    elif meeting.notice_sent_at:
        out.append(Step("notice", "Notice", "done", f"Sent {_day(meeting.notice_sent_at)}"))
    elif held or cancelled:
        out.append(Step("notice", "Notice", "skipped", "Not sent"))
    else:
        out.append(Step("notice", "Notice", "", "Not sent yet"))
    # 2. Agenda
    _intro, typed = agenda.text_agenda(meeting.agenda)
    count = items + len(typed)
    if count:
        out.append(Step("agenda", "Agenda", "done", f"{count} item{'s' if count != 1 else ''}"))
    elif held or cancelled:
        out.append(Step("agenda", "Agenda", "skipped", "No items"))
    else:
        out.append(Step("agenda", "Agenda", "", "No items yet"))
    # 3. Packet (optional: passed by once the meeting is held)
    if packets:
        built = " and ".join(
            {"owner": "owner", "board": "board"}[v] for v in ("owner", "board") if v in packets
        )
        out.append(Step("packet", "Packet", "done", f"{built.capitalize()} built"))
    elif held or cancelled:
        out.append(Step("packet", "Packet", "skipped", "None built"))
    else:
        out.append(Step("packet", "Packet", "", "Not built yet"))
    # 4. Meeting
    if cancelled:
        out.append(Step("meeting", "Canceled", "outcome", _day(meeting.starts_at)))
    elif held:
        out.append(Step("meeting", "Meeting", "done", f"Held {_day(meeting.starts_at)}"))
    elif timezone.now() >= meeting.starts_at:
        out.append(Step("meeting", "Meeting", "", "Under way: mark it held after"))
    else:
        out.append(Step("meeting", "Meeting", "", _day(meeting.starts_at)))
    # 5. Minutes
    if cancelled:
        pass
    elif approval is not None and (publication is not None or executive):
        detail = (
            f"Approved {_day_date(approval.approved_on)}"
            if executive
            else f"Approved, published {_day(publication.published_at)}"
        )
        out.append(Step("minutes", "Minutes", "done", detail))
    elif approval is not None:
        out.append(Step("minutes", "Minutes", "", "Approved, not yet published"))
    elif publication is not None:
        out.append(Step("minutes", "Minutes", "", "Published, not yet approved"))
    elif meeting.minutes_document_id:
        out.append(Step("minutes", "Minutes", "", "Draft attached"))
    else:
        out.append(Step("minutes", "Minutes", "", "After the meeting"))
    current = next((s for s in out if s.status == ""), None)
    for s in out:
        if s.status == "":
            s.status = "current" if s is current else "future"
    return out


def _day_date(value) -> str:
    return f"{value:%b} {value.day}"


def next_line(meeting, current: Step | None, *, approval, publication, notice_by) -> str:
    """What the board does next, in one line ("" when nothing waits)."""
    if current is None:
        return ""
    key = current.key
    if key == "notice":
        if timezone.now() >= meeting.starts_at:
            return "Mark the meeting held, then upload its minutes"
        if notice_by and notice_by < timezone.localdate():  # #698: never a day already past
            return (
                f"The last day to send owners the notice was {_day_date(notice_by)}: move the "
                "meeting to a later date, or send it now if the matter can't wait"
            )
        return (
            f"Send the notice to owners by {_day_date(notice_by)}"
            if notice_by
            else "Send the notice to owners"
        )
    if key == "agenda":
        return "Put items on the agenda"
    if key == "packet":
        return "Build the packet for the board and owners"
    if key == "meeting":
        if timezone.now() >= meeting.starts_at:
            return "Mark the meeting held, then upload its minutes"
        return "Hold the meeting; record the board's votes on each item"
    if approval is None and not meeting.minutes_document_id:
        return "Upload the minutes"
    if approval is None:
        return "Approve the minutes (usually at the next meeting)"
    if publication is None:
        return "Publish the agenda and minutes to owners"
    return ""


def notice_rule(meeting) -> dict:
    """The owners' notice rule (days and citation), the first and the last day
    to send it, and whether its letters are still to be mailed, for the Notice
    step: the legal step stays visible (decision 3)."""
    from community.rule_input import is_demo_citation
    from governance import services
    from governance.models import MeetingKind, MeetingStatus

    if meeting.kind == MeetingKind.EXECUTIVE:
        return {}
    days, citation = services.required_notice(meeting)
    if days is None:
        return {"days": None, "citation": "", "send_by": None}
    if is_demo_citation(citation):
        citation = "demo data, not a real document"
    opens = services.notice_opens(meeting)
    dropped = services.notice_letters_dropped(meeting)
    unnamed = services.notice_unnamed(meeting)
    # Each matter a notice names, the second one's too: its letters may still wait.
    named = [key for key in services.notice_matters(meeting) if key not in unnamed]
    went_out = timezone.localdate(meeting.notice_sent_at or timezone.now())
    return {
        "days": days,
        "citation": citation,
        "send_by": services.notice_mail_by(meeting),
        # Only when it is too early: it can't go out yet, or went out too soon.
        "opens": opens if opens and opens > went_out else None,
        # Set for the meeting since the notice went out: a second one names it.
        "unnamed": list(unnamed.values()) if meeting.status == MeetingStatus.SCHEDULED else [],
        "letters_waiting": meeting.status == MeetingStatus.SCHEDULED
        and meeting.notice_sent_at is not None
        and services.notice_given_at(meeting, named) is None
        and not dropped,
        # Its letters were closed as not sent: the notice is given again.
        "letters_dropped": meeting.status == MeetingStatus.SCHEDULED and dropped,
    }
