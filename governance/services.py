from __future__ import annotations

import copy
import datetime

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community import services as community_services
from community.models import Lot, Ownership, Person
from community.rules import rule, rule_with_citation
from core import pdf, request_cache
from core.locks import lock
from core.policy import SYSTEM, can, require
from core.policy import invalidate_roles as _invalidate_roles
from core.scoping import system_access
from core.site_name import short_name
from core.text import ended, single_line
from core.workflow import Stages, Transition, Workflow, outcome, stage
from governance.models import (
    OWNER_MEETING_KINDS,
    Attendance,
    Ballot,
    Election,
    Meeting,
    MeetingKind,
    MeetingStatus,
    RecordsRequest,
    Resolution,
    SecretChoice,
    Vote,
    VoteKind,
    VoteOption,
    VoteStatus,
)


class GovernanceError(ValueError):
    pass


# --- Meetings ----------------------------------------------------------------------


def _clean_where(location, join_url, starts_at, ends_at) -> tuple[str, str]:
    """A new meeting's place and/or join link (at least one; both for a
    hybrid meeting) and a sensible end (D49)."""
    from django.core.exceptions import ValidationError

    from comms.calendar_links import clean_join_url

    try:
        join_url = clean_join_url(join_url)
    except ValidationError as exc:
        raise GovernanceError(" ".join(exc.messages)) from exc
    location = single_line(location or "")[:200]
    if not location and not join_url:
        raise GovernanceError("Say where the meeting is: a place, a link to join online, or both.")
    if ends_at is not None and ends_at < starts_at:
        raise GovernanceError("A meeting cannot end before it starts.")
    return location, join_url


def _mode_of(location: str, join_url: str) -> str:
    from governance.models import AttendMode

    if location and join_url:
        return AttendMode.BOTH
    return AttendMode.ONLINE if join_url else AttendMode.IN_PERSON


def clean_new_place(new_place: dict | None) -> dict | None:
    """A new meeting place: a street address (street, town and ZIP all
    given; a 5-digit or ZIP+4 code), and an optional name. Never a web
    link (owner 2026-12-16)."""
    import re

    if not new_place:
        return None
    out = {
        k: single_line(new_place.get(k) or "")[:n]
        for k, n in (("name", 80), ("street", 120), ("town", 80), ("zip_code", 10))
    }
    if not any(out.values()):
        return None
    if not (out["street"] and out["town"] and out["zip_code"]):
        raise GovernanceError("Give the new place's street, town and ZIP code.")
    if not re.fullmatch(r"\d{5}(-\d{4})?", out["zip_code"]):
        raise GovernanceError("The ZIP code is 5 digits (or ZIP+4).")
    if any(("://" in v or v.lower().startswith("www.")) for v in out.values()):
        raise GovernanceError("A place is a street address. Put a web link under Online.")
    return out


def _resolve_place(attend_mode, place, new_place, location, join_url, *, actor):
    """The meeting's mode, saved place and one-line place text. With a mode
    (the meeting form, owner 2026-12-16) the place and link must match it;
    without one (older callers) the mode follows what was given."""
    from governance.models import AttendMode, MeetingPlace

    if not attend_mode:
        return _mode_of(location, join_url), None, location
    if attend_mode not in AttendMode.values:
        raise GovernanceError("Choose in person, online or both.")
    needs_place = attend_mode in (AttendMode.IN_PERSON, AttendMode.BOTH)
    needs_link = attend_mode in (AttendMode.ONLINE, AttendMode.BOTH)
    new_place = clean_new_place(new_place)
    if needs_place:
        if new_place:
            place = MeetingPlace.objects.create(created_by=actor, **new_place)
        if place is None:
            raise GovernanceError("Choose where the meeting is, or add a new place.")
        location = place.label[:200]
    else:
        place, location = None, ""
    if needs_link and not join_url:
        raise GovernanceError("Give the link to the online meeting.")
    if not needs_link and join_url:
        raise GovernanceError("An in-person meeting has no online link: choose Both instead.")
    return attend_mode, place, location


def create_meeting(
    *,
    title,
    kind,
    starts_at,
    location="",
    join_url="",
    attend_mode="",
    place=None,
    new_place=None,
    ends_at=None,
    agenda="",
    committee=None,
    actor,
    request=None,
):
    require(actor, "meeting.manage")
    if kind not in MeetingKind.values or not single_line(title):
        raise GovernanceError("A meeting needs a title and a type.")
    # 0.90.0 review C-4: a committee meeting belongs to its committee (whose
    # chair runs its check-in); no other kind has one.
    if committee is not None and kind != MeetingKind.COMMITTEE:
        raise GovernanceError("Only a committee meeting belongs to a committee.")
    with transaction.atomic():
        if attend_mode:
            from django.core.exceptions import ValidationError

            from comms.calendar_links import clean_join_url

            try:
                join_url = clean_join_url(join_url)
            except ValidationError as exc:
                raise GovernanceError(" ".join(exc.messages)) from exc
            attend_mode, place, location = _resolve_place(
                attend_mode, place, new_place, location, join_url, actor=actor
            )
        location, join_url = _clean_where(location, join_url, starts_at, ends_at)
        if not attend_mode:
            attend_mode = _mode_of(location, join_url)
        meeting = Meeting.objects.create(
            title=single_line(title)[:200],
            kind=kind,
            starts_at=starts_at,
            ends_at=ends_at,
            location=location,
            join_url=join_url,
            attend_mode=attend_mode,
            place=place,
            agenda=agenda,
            committee=committee,
            created_by=actor,
        )
        # One agenda (R1, R2, owner 2026-12-17): a board meeting's typed
        # lines and its standard items (call to order, the previous
        # minutes) are agenda items; only prose stays as its introduction.
        from governance import minutes_item

        intro = minutes_item.add_standard_items(meeting, agenda, actor=actor, request=request)
        if kind == MeetingKind.BOARD:
            # BUG-006: a meeting created between two scheduled ones takes the
            # earlier minutes; the later one now approves this meeting's.
            minutes_item.refresh_later_items(actor=actor, request=request)
        if intro != agenda:
            Meeting.objects.filter(pk=meeting.pk).update(agenda=intro)
            meeting.agenda = intro
        record_event(
            "meeting.created", actor=actor, request=request, target=meeting, metadata={"kind": kind}
        )
        _add_to_calendar(meeting, actor=actor, request=request)
    return meeting


def _add_to_calendar(meeting: Meeting, *, actor, request=None) -> None:
    """Put the meeting on the community calendar. Executive sessions never go
    on it: owners must not learn of them from the calendar. The place, join
    link and end are mirrored onto the event (D49)."""
    if meeting.kind == MeetingKind.EXECUTIVE:
        return
    from comms import services as comms_services

    event = comms_services.create_event(
        title=meeting.title,
        starts_at=meeting.starts_at,
        ends_at=meeting.ends_at,
        location=meeting.location,
        # Owner 2026-12-16: never the video link itself; the meeting's
        # calendar entry and file carry the portal's join page instead
        # (comms.calendar_links.item_for_meeting).
        join_url="",
        description=(
            f"{meeting.get_kind_display()}. The agenda and minutes are on the meeting page."
        ),
        actor=actor,
        request=request,
    )
    Meeting.objects.filter(pk=meeting.pk).update(calendar_event=event)
    meeting.calendar_event = event


def meeting_event_ids() -> set[int]:
    """Calendar events that belong to a meeting (the calendar sends people to
    the meeting page and leaves cancelling to it)."""
    return set(
        Meeting.objects.filter(calendar_event__isnull=False).values_list(
            "calendar_event_id", flat=True
        )
    )


def meeting_for_event(event, user) -> Meeting | None:
    """The meeting behind a calendar event, if this person may open it."""
    return Meeting.objects.for_user(user).filter(calendar_event=event).first()


# --- Meetings on the calendar (D49: Meetings merged into Calendar) ---------------------


def meetings_for_events(event_ids, user) -> dict[int, Meeting]:
    """The meetings behind these calendar events that this person may open,
    by event id."""
    rows = Meeting.objects.for_user(user).filter(calendar_event_id__in=list(event_ids))
    return {m.calendar_event_id: m for m in rows}


def upcoming_meetings_off_calendar(user, since):
    """Coming meetings this person may open that have no calendar event:
    executive sessions (only in the board's view, by Meeting.objects.for_user)
    and meetings from before meetings made their own events."""
    return Meeting.objects.for_user(user).filter(calendar_event__isnull=True, starts_at__gte=since)


def past_meetings(user, before, limit: int = 200) -> list[dict]:
    """Past meetings this person may open, newest first, each with its
    minutes approval (None while the minutes are a draft, D34-fixgov)."""
    rows = list(
        Meeting.objects.for_user(user).filter(starts_at__lt=before).order_by("-starts_at")[:limit]
    )
    return [{"meeting": m, "approval": minutes_approval(m)} for m in rows]


def required_notice(meeting: Meeting) -> tuple[int | None, str]:
    """(days, citation) of the notice owners must get of this meeting: the
    governing rule; for an owners' meeting never less than the Act's ten days
    (68 Pa.C.S. § 5308(a)), and 14 when it votes on an amendment
    (§ 5306(a)(6)(ii)). (None, "") when no notice period applies."""
    from governance import statute_rules

    if meeting.kind == MeetingKind.EXECUTIVE:
        return None, ""
    days, citation = rule_with_citation("meeting.owner_notice_days")
    days = None if days is None else int(days)
    if meeting.kind in OWNER_MEETING_KINDS:
        if days is None or days < statute_rules.NOTICE_MIN_DAYS:
            days, citation = statute_rules.NOTICE_MIN_DAYS, statute_rules.NOTICE_CITATION
        if days < statute_rules.AMENDMENT_NOTICE_DAYS and statute_rules.takes_amendment(meeting):
            days, citation = statute_rules.AMENDMENT_NOTICE_DAYS, statute_rules.AMENDMENT_CITATION
    return days, citation or ""


def notice_opens(meeting: Meeting) -> datetime.date | None:
    """The first day the notice of an owners' meeting may go out: not more
    than 60 days before it (68 Pa.C.S. § 5308(a))."""
    from governance import statute_rules

    if meeting.kind not in OWNER_MEETING_KINDS:
        return None
    return timezone.localdate(meeting.starts_at) - datetime.timedelta(
        days=statute_rules.NOTICE_MAX_DAYS
    )


def notice_matters(meeting: Meeting) -> dict[str, str]:
    """The amendments, owners' votes and board elections set for the meeting: a
    key for each, kept with the notice that names it, and the notice's line."""
    from governance.models_amendments import Amendment

    out = {}
    for a in Amendment.objects.filter(ballot__meeting=meeting).order_by(
        "ballot_id", "position", "pk"
    ):
        nature = single_line(a.summary or a.heading)
        out[f"amendment:{a.pk}"] = (
            f"Proposed amendment to the {a.get_document_display()}, section {a.section}"
            f"{f': {nature}' if nature else ''}"
        )
    votes = Vote.objects.filter(meeting=meeting, kind=VoteKind.FORMAL, amendment__isnull=True)
    for v in votes.order_by("pk"):
        out[f"vote:{v.pk}"] = f"Owners' vote: {single_line(v.title)}"
    for e in Election.objects.filter(meeting=meeting).order_by("pk"):
        out[f"election:{e.pk}"] = f"Election of the board: {single_line(e.title)}"
    return out


def _notices_given(meeting: Meeting) -> list[dict]:
    from comms import services as comms

    return comms.owner_communication_given(NOTICE_KIND, meeting.pk)


def _names(notice: dict, key: str) -> bool:
    """A notice from before the matters were kept with it counts for every matter."""
    named = notice["facts"].get("matters")
    return named is None or key in named


def notice_unnamed(meeting: Meeting) -> dict[str, str]:
    """What was set for an owners' meeting after its notice went out, and no
    notice names yet: a second notice has to (68 Pa.C.S. § 5308(a)). A notice
    whose letters were closed as not sent names nothing."""
    if meeting.notice_sent_at is None or meeting.kind not in OWNER_MEETING_KINDS:
        return {}
    sent = _notices_given(meeting)
    if not sent:  # sent before notices were owner communications
        return {}
    return {
        key: line
        for key, line in notice_matters(meeting).items()
        if not any(_names(n, key) for n in sent if not n["not_sent"])
    }


def notice_letters_dropped(meeting: Meeting) -> bool:
    """Whether the letters of every notice sent for this meeting were closed
    as not sent, so the owners who get it by mail were given none."""
    if meeting.notice_sent_at is None:
        return False
    sent = _notices_given(meeting)
    return bool(sent) and all(n["not_sent"] for n in sent)


def may_notice_again(meeting: Meeting) -> bool:
    """Whether a notice may follow one that went out: something isn't named
    yet, or the letters were never sent."""
    return bool(notice_unnamed(meeting)) or notice_letters_dropped(meeting)


def notice_given_at(meeting: Meeting, matters=()) -> datetime.datetime | None:
    """When the owners had been given notice of the meeting (and of each of
    ``matters``, keys of ``notice_matters``): when it went out, or the day its
    last letters were mailed if that is later (68 Pa.C.S. § 5308(b): notice by
    mail is given when deposited in the mail). None while it has not gone out
    or its letters are not recorded as mailed."""
    if meeting.notice_sent_at is None:
        return None
    sent = _notices_given(meeting)
    if not sent:  # sent before notices were owner communications
        return meeting.notice_sent_at

    def first(notices) -> datetime.datetime | None:
        days = [n["given_at"] for n in notices if n["given_at"] is not None]
        return min(days) if days else None

    each = [first(sent)] + [first([n for n in sent if _names(n, key)]) for key in matters]
    return None if None in each else max(*each, meeting.notice_sent_at)


def notice_shortfall_days(meeting: Meeting, sent_at=None) -> int | None:
    """Days short of the required owner notice, or None if fine/unknown."""
    required, _citation = required_notice(meeting)
    if required is None:
        return None
    sent_at = sent_at or timezone.now()
    given = (timezone.localdate(meeting.starts_at) - timezone.localdate(sent_at)).days
    return max(0, required - given) or None


def notice_fits_on(meeting: Meeting) -> datetime.date | None:
    """The first day this meeting could be held with its full notice sent today."""
    required, _citation = required_notice(meeting)
    return None if required is None else timezone.localdate() + datetime.timedelta(days=required)


def portal_join_url(meeting: Meeting) -> str:
    """The portal's join page for the meeting (owner 2026-12-16): what
    notices, calendar files and invitations link to instead of the video
    link, so whoever joins signs in and is counted."""
    return settings.PORTAL_BASE_URL + reverse("meeting_join", args=[meeting.pk])


def _notice_where(meeting: Meeting) -> str:
    """Where, for the notice email. Online, the portal's join page (owner
    2026-12-16, replacing D49 amended): the video link itself is never
    sent; the join page asks each person to sign in and logs them."""
    online = meeting.is_online
    if meeting.has_place and meeting.location and online:
        return f"{meeting.location}, or online: {portal_join_url(meeting)}"
    if online:
        return f"Online: {portal_join_url(meeting)}"
    return meeting.location or "see the portal"


def meeting_notice_values(meeting: Meeting) -> dict:
    """The meeting's facts for a paper notice (D55): the same title, time,
    place and join link as the notice email (D49 amended), the portal link
    for the agenda, and default wording. Executive sessions are never
    noticed to owners. The caller has fetched the meeting through its
    scoping and checked ``mail.print``."""
    if meeting.kind == MeetingKind.EXECUTIVE:
        raise GovernanceError("Executive sessions are not noticed to owners.")
    when = timezone.localtime(meeting.starts_at)
    values = {
        "meeting_title": single_line(meeting.title),
        "meeting_kind": meeting.get_kind_display().lower(),
        "meeting_when": f"{when:%A, %B} {when.day}, {when.year} at {when:%-I:%M %p}",
        "meeting_where": _notice_where(meeting),
        "join_link": portal_join_url(meeting) if meeting.is_online else "",
        "agenda_link": settings.PORTAL_BASE_URL + reverse("meeting_detail", args=[meeting.pk]),
        "meeting_agenda": "\n".join(notice_agenda(meeting)),
    }
    subject = "Notice of {meeting_kind}: {meeting_title}"
    body = (
        "The {association} gives notice of the {meeting_kind}.\n\n"
        "{meeting_title}\nWhen: {meeting_when}\nWhere: {meeting_where}\n\n"
        + ("Agenda:\n{meeting_agenda}\n\n" if values["meeting_agenda"] else "")
        + "You can read the agenda and details online (sign in first): "
        "{agenda_link}\n\n"
        "If you have questions, please contact {contact}."
    )
    return {"values": values, "subject": subject, "body": body}


def notice_agenda(meeting: Meeting) -> list[str]:
    """What the notice says the meeting takes up (68 Pa.C.S. § 5308(a): the
    items on the agenda, "including the general nature of any proposed
    amendment"): the public agenda as owners see it (never a private item),
    then each amendment, owners' vote and board election set for the meeting."""
    from governance import agenda

    found = agenda.owner_agenda(meeting)
    lines = [single_line(x) for x in found["intro"].splitlines() if x.strip()]
    lines += [f"{r['n']}. {single_line(r['title'])}" for r in found["rows"]]
    lines += notice_matters(meeting).values()
    return lines


def _check_noticeable(meeting: Meeting, actor) -> None:
    require(actor, "meeting.manage")
    if meeting.kind == MeetingKind.EXECUTIVE:
        raise GovernanceError("Executive sessions are not noticed to owners.")
    if meeting.status != MeetingStatus.SCHEDULED:
        raise GovernanceError("Only scheduled meetings can be noticed.")


def named_matters(keys) -> list[str]:
    """What a notice named, as it reads on the notice's page: the titles behind the
    keys ``notice_matters`` gives. One deleted since is left out."""
    from governance.models_amendments import Amendment

    out = []
    for key in keys or []:
        kind, _, pk = str(key).partition(":")
        if not pk.isdigit():
            continue
        if kind == "amendment" and (a := Amendment.objects.filter(pk=pk).first()):
            out.append(f"Proposed amendment to the {a.get_document_display()}, section {a.section}")
        elif kind == "vote" and (v := Vote.objects.filter(pk=pk).first()):
            out.append(f"Owners' vote: {single_line(v.title)}")
        elif kind == "election" and (e := Election.objects.filter(pk=pk).first()):
            out.append(f"Election of the board: {single_line(e.title)}")
    return out


NOTICE_KIND = "meeting"  # comms CommunicationKind


def meeting_notice_wording(meeting: Meeting) -> tuple[str, str, dict]:
    """The notice's subject, body and facts, written once for email and
    paper alike (owner 2026-12-07): the meeting's title, kind, time, place,
    agenda (68 Pa.C.S. § 5308(a)), join link and portal link (D49 amended, D55)."""
    from community.models import CommunityProfile

    found = meeting_notice_values(meeting)
    profile = CommunityProfile.get()
    values = {
        "association": profile.legal_name or settings.SITE_NAME,
        "contact": pdf.letter_contact(profile),
        # The agenda last: its own words are never read as placeholders.
        **found["values"],
    }

    def fill(text: str) -> str:
        for key, value in values.items():
            text = text.replace("{" + key + "}", str(value))
        return text

    facts = {
        "meeting": values["meeting_title"],
        "when": values["meeting_when"],
        "where": values["meeting_where"],
        "notice days required": required_notice(meeting)[0],
        "matters": list(notice_matters(meeting)),
    }
    body = fill(found["body"])
    from governance import statute_rules

    extra = statute_rules.notice_sentence(meeting)  # § 5756(b)(2), via § 5309(a)(2)
    from governance import elections

    for words in (extra, elections.proxies_sentence(meeting)):
        if words:
            body = f"{body.rstrip()}\n\n{words}\n"
    return fill(found["subject"]), body, facts


def notice_mail_by(meeting: Meeting) -> datetime.date | None:
    """The last day the paper notice can be mailed and still give the
    owners the notice this meeting needs (``required_notice``)."""
    required, _citation = required_notice(meeting)
    if required is None:
        return None
    return timezone.localdate(meeting.starts_at) - datetime.timedelta(days=required)


def _notice_meeting(comm) -> Meeting:
    with system_access("meeting notice"):
        return Meeting.objects.get(pk=comm.source_id)


def _notice_on_release(comm, release, actor, request) -> None:
    """The board approved the notice: the meeting records it went out (as
    before), with the notice-rule check, and the chosen recurring deadline
    is marked done. Refused, with nothing sent, once the meeting is canceled
    or its time has passed: the notice may have waited for its approval."""
    from comms import services as comms

    meeting = _notice_meeting(comm)
    if meeting.status != MeetingStatus.SCHEDULED or meeting.starts_at <= timezone.now():
        why = (
            "was canceled"
            if meeting.status == MeetingStatus.CANCELLED
            else "has already taken place"
        )
        raise comms.owner_communication_error()(
            f"This meeting {why}, so its notice can't go out. Cancel the notice instead."
        )
    opens = notice_opens(meeting)
    if opens is not None and timezone.localdate(release.released_at) < opens:
        raise comms.owner_communication_error()(
            "The notice of an owners' meeting goes out at most 60 days before it (68 Pa.C.S. "
            f"§ 5308(a)): approve it on or after {opens:%B} {opens.day}, {opens.year}."
        )
    named = (comm.facts or {}).get("matters")
    # Drafted before 0.191.0: it kept no list, so it is drafted again too.
    if meeting.kind in OWNER_MEETING_KINDS and set(notice_matters(meeting)) - set(named or ()):
        raise comms.owner_communication_error()(
            "A vote, an amendment or an election was added to this meeting after the notice was "
            "drafted, and the notice doesn't name it. Cancel this notice and draft it again."
        )
    shortfall = notice_shortfall_days(meeting, sent_at=release.released_at)
    # A second notice names what was added; the first one's day stands for the rest.
    Meeting.objects.filter(pk=meeting.pk, notice_sent_at__isnull=True).update(
        notice_sent_at=release.released_at
    )
    record_event(
        "meeting.noticed",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=meeting,
        metadata={
            "emailed": release.email_people,
            "paper": release.paper_people,
            "short_days": shortfall or 0,
        },
    )
    deadline_id = (comm.options or {}).get("deadline_id")
    if deadline_id:
        import contextlib

        # The deadline may have been closed meanwhile: the notice still goes.
        with contextlib.suppress(GovernanceError):
            complete_notice_deadline(meeting, deadline_id, actor=actor, request=request)


def _notice_mailing_defaults(comm) -> dict:
    from comms import papermail

    return papermail.source_defaults(meeting=_notice_meeting(comm))


def register_notice() -> None:
    """The meeting notice is an owner communication (owner 2026-12-07)."""
    from comms import services as comms

    def mail_by(comm):
        return notice_mail_by(_notice_meeting(comm))

    def over(comm):
        with system_access("meeting notice"):
            canceled = Meeting.objects.filter(
                pk=comm.source_id, status=MeetingStatus.CANCELLED
            ).exists()
        return "The meeting was canceled" if canceled else ""

    comms.register_communication_source(
        NOTICE_KIND,
        comms.communication_source(
            label="meeting notice",
            title=lambda comm: f"the notice of {single_line(_notice_meeting(comm).title)}",
            url=lambda comm: reverse("meeting_detail", args=[comm.source_id]),
            on_release=_notice_on_release,
            mailing_defaults=_notice_mailing_defaults,
            mail_by=mail_by,
            over=over,
            deadline_words="later than that gives owners less notice than the governing rule "
            "(meeting.owner_notice_days) requires",
        ),
    )


def notice_status(meeting: Meeting) -> dict | None:
    from comms import services as comms

    return comms.owner_communication_status(NOTICE_KIND, meeting.pk)


def draft_notice(meeting: Meeting, *, actor, deadline_id=None, request=None):
    """Draft the meeting notice for the board's approval (owner 2026-12-07:
    the manager or a board member drafts; only a board member, never the
    drafter, approves; then email and paper go out together). ``deadline_id``:
    a recurring deadline to mark done when it goes out."""
    from comms import services as comms

    _check_noticeable(meeting, actor)
    again = may_notice_again(meeting)
    if meeting.notice_sent_at and not again:
        raise GovernanceError("The notice for this meeting has already been sent.")
    if meeting.starts_at <= timezone.now():
        raise GovernanceError("This meeting's time has passed, so it can't be noticed.")
    if meeting.kind in OWNER_MEETING_KINDS and not notice_agenda(meeting):
        raise GovernanceError(
            "Put the items on the agenda first: the notice must list them (68 Pa.C.S. § 5308(a))."
        )
    subject, body, facts = meeting_notice_wording(meeting)
    try:
        return comms.draft_owner_communication(
            kind=NOTICE_KIND,
            source_id=meeting.pk,
            subject=subject,
            body=body,
            facts=facts,
            options={"deadline_id": deadline_id} if deadline_id else {},
            again=again,
            actor=actor,
            request=request,
        )
    except comms.owner_communication_error() as exc:
        raise GovernanceError(str(exc)) from exc


def send_notice(meeting: Meeting, *, actor, approver, request=None) -> dict:
    """Draft, approve and email the notice at once: demo data and the
    simulation only (no page calls it). ``approver`` is a board member other
    than ``actor`` (or a list of them: two at the High security level), with
    every approval rule applied."""
    from comms import owner_comms

    comm = draft_notice(meeting, actor=actor, request=request)
    try:
        st = owner_comms.approve_with(comm, approver, request=request)
    except owner_comms.CommunicationError as exc:
        raise GovernanceError(str(exc)) from exc
    owner_comms.deliver_now(comm)
    meeting.refresh_from_db()
    return {
        "emailed": st.release.email_people,
        "paper": st.release.paper_people,
        "short_days": notice_shortfall_days(meeting, sent_at=st.release.released_at),
        "communication": comm,
    }


def notice_deadlines(meeting: Meeting) -> tuple[list, int | None]:
    """Recurring deadlines (Tasks and deadlines) that sending this meeting's notice can
    mark done: the active "Meetings and elections" items. For an annual
    meeting, the annual-meeting item is offered first."""
    if meeting.kind == MeetingKind.EXECUTIVE or meeting.status != MeetingStatus.SCHEDULED:
        return [], None
    from operations.models import ComplianceCategory, ComplianceItem

    items = list(
        ComplianceItem.objects.unscoped("notice deadlines: compliance items").filter(
            active=True, category=ComplianceCategory.GOVERNANCE
        )
    )
    default = None
    if meeting.kind == MeetingKind.ANNUAL:
        default = next((i.pk for i in items if "annual" in i.title.lower()), None)
    return items, default


def complete_notice_deadline(meeting: Meeting, item_id: int, *, actor, request=None):
    """Mark the chosen recurring deadline done once the notice went out
    (through the operations service, which checks the permission)."""
    from operations import services as operations_services
    from operations.models import ComplianceCategory, ComplianceItem

    require(actor, "meeting.manage")
    if meeting.kind == MeetingKind.EXECUTIVE:
        raise GovernanceError("Executive sessions are not noticed to owners.")
    item = (
        ComplianceItem.objects.unscoped("complete notice deadline: compliance items")
        .filter(active=True, category=ComplianceCategory.GOVERNANCE, pk=item_id)
        .first()
    )
    if item is None:
        raise GovernanceError("That deadline is not open.")
    try:
        return operations_services.complete_compliance_item(item, actor=actor, request=request)
    except operations_services.OperationsError as exc:
        raise GovernanceError(str(exc)) from exc


def set_meeting_status(meeting, status, *, actor, request=None):
    require(actor, "meeting.manage")
    if status not in (MeetingStatus.HELD, MeetingStatus.CANCELLED):
        raise GovernanceError("Only a scheduled meeting can be marked held or canceled.")
    with transaction.atomic():
        # Aikido hardening (0.133): the meeting row is locked and read again, so a
        # cancel and a live vote opening at the same moment are taken one at a time
        # (live_meeting._running locks the same row first) and a meeting already
        # held or canceled by someone else is refused.
        current = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if current.status != MeetingStatus.SCHEDULED:
            raise GovernanceError("Only a scheduled meeting can be marked held or canceled.")
        if status == MeetingStatus.CANCELLED:
            from governance import statute_rules

            try:
                statute_rules.check_cancel(current, actor=actor)
            except statute_rules.StatuteError as exc:
                raise GovernanceError(str(exc)) from exc
            from governance import live_meeting

            if live_meeting.open_decision(current) is not None:
                # A vote open at its live meeting is closed first, so no item is
                # left voting on a canceled meeting (Aikido, 0.133).
                raise GovernanceError("A vote is open at this meeting's live page: close it first.")
        Meeting.objects.filter(pk=meeting.pk).update(status=status)
        record_event(
            "meeting.status_changed",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"status": status},
        )
        if status == MeetingStatus.CANCELLED and current.kind == MeetingKind.BOARD:
            # BUG-006: a canceled meeting's minutes item goes to the next upcoming
            # meeting, and the one after it approves the right minutes again.
            from governance import minutes_item

            minutes_item.refresh_later_items(actor=actor, request=request)
        if status == MeetingStatus.CANCELLED and meeting.calendar_event_id:
            from comms import services as comms_services
            from comms.models import Event

            event = Event.objects.get(pk=meeting.calendar_event_id)
            if not event.cancelled:
                comms_services.cancel_event(event, actor=actor, request=request)
    meeting.status = status


def attach_minutes(meeting, document, *, actor, request=None):
    require(actor, "meeting.manage")
    with transaction.atomic():
        current = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if current.minutes_document_id and current.minutes_document_id != document.pk:
            # Review D6: corrections are new versions of the same document, so
            # the record of which minutes were adopted never silently changes.
            raise GovernanceError(
                "Minutes are already attached. Publish a corrected version of that "
                "document instead."
            )
        Meeting.objects.filter(pk=meeting.pk).update(minutes_document=document)
        if meeting.kind == MeetingKind.EXECUTIVE:
            from governance.minutes_withheld import withhold_from_recused

            withhold_from_recused(meeting, document)
    record_event(
        "meeting.minutes_attached",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"document_id": document.pk},
    )


def upload_minutes(meeting, *, file, title="", actor, request=None):
    """Upload the minutes straight from the meeting page: a new document in
    Meeting minutes (through the documents service, with its file checks),
    attached to the meeting. Executive-session minutes are board only."""
    from documents import services as document_services
    from documents.models import Category, Visibility

    require(actor, "meeting.manage")
    require(actor, "document.manage")
    if Meeting.objects.filter(pk=meeting.pk, minutes_document__isnull=False).exists():
        raise GovernanceError(
            "Minutes are already attached. Publish a corrected version of that document instead."
        )
    when = timezone.localtime(meeting.starts_at).strftime("%B %-d, %Y")
    try:
        with document_services.keeps_infected(actor, request), transaction.atomic():
            document = document_services.create_document(
                title=single_line(title)[:200] or f"Minutes: {meeting.title} ({when})"[:200],
                category=Category.MINUTES,
                visibility=Visibility.BOARD
                if meeting.kind == MeetingKind.EXECUTIVE
                else Visibility.OWNERS,
                file=file,
                actor=actor,
                request=request,
            )
            attach_minutes(meeting, document, actor=actor, request=request)
    except document_services.DocumentError as exc:
        raise GovernanceError(str(exc)) from exc
    return document


# The note on a version the agenda's ``publish`` filed itself; a file the board adds says
# something else.
REPUBLISHED = "Republished"


def minutes_approval(meeting):
    """The board's approval of the meeting's minutes as they stand now (the
    attached document's current version), or None while they are a draft. A
    corrected version published after approval is a draft again."""
    if not meeting.minutes_document_id:
        return None
    return request_cache.remember(
        f"minutes.approval:{meeting.pk}:{meeting.minutes_document_id}",
        lambda: _minutes_approval(meeting),
    )


def _minutes_approval(meeting):
    from governance.models import MinutesApproval

    with system_access("minutes approval status"):
        from documents import esign
        from documents.models import Document

        current, sha256, note = (
            Document.objects.filter(pk=meeting.minutes_document_id)
            .values_list("current_version_id", "current_version__sha256", "current_version__note")
            .first()
        ) or (None, "", "")
    if current is None:
        return None
    # The portal's own copy of signed minutes without the Signing Details sheet is the same
    # minutes: nobody approves them again.
    same = Q(version_id=current) | Q(version_id__in=esign.first_signed(current))
    if note == REPUBLISHED:  # the very file the board approved, put back by the portal (#590)
        same |= Q(version__sha256=sha256)
    return (
        MinutesApproval.objects.filter(
            same, meeting=meeting, document_id=meeting.minutes_document_id
        )
        .select_related("recorded_by")
        .first()
    )


def approve_minutes(
    meeting,
    *,
    approved_on=None,
    note="",
    version_id=None,
    live_majority=False,
    actor,
    request=None,
):
    """Record that the board approved the meeting's attached minutes: the
    version the board member read (``version_id``, from the form), refused
    if another version has been published since (fixres BUG-006); internal
    callers may leave it out for the current version. Minutes written at a
    live meeting are approved by the board's majority there, so only their
    own publishing step (``live_majority``) records their first approval. A
    board decision: the manager may attach drafts but not approve them (SEC-003). Append-only
    and audited."""
    from governance.models import MinutesApproval

    require(actor, "minutes.adopt")
    approved_on = approved_on or timezone.localdate()
    # The guided meeting (D-LIVE): a disputed phone vote blocks approval.
    from governance import live_meeting

    live_meeting.refuse_minutes_with_disputes(meeting, GovernanceError)
    if not live_majority:
        from governance.models import LiveMinutes

        if LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=True).exists():
            raise GovernanceError(
                "These minutes were written at a live meeting: each board member approves "
                "them on the meeting's minutes page, and a majority publishes them."
            )
    with transaction.atomic():
        current = Meeting.objects.select_for_update().get(pk=meeting.pk)
        if not current.minutes_document_id:
            raise GovernanceError("Attach the minutes before marking them approved.")
        if current.status != MeetingStatus.HELD:
            raise GovernanceError("Only minutes of a held meeting can be approved.")
        if approved_on > timezone.localdate():
            raise GovernanceError("The approval date can't be in the future.")
        if approved_on < timezone.localdate(current.starts_at):
            raise GovernanceError("The approval date can't be before the meeting.")
        with system_access("approve minutes"):
            from documents.models import Document

            document = Document.objects.select_related("current_version").get(
                pk=current.minutes_document_id
            )
        version = document.current_version
        if version is None:
            raise GovernanceError("The minutes document has no file yet.")
        if version_id is not None and version.pk != version_id:
            raise GovernanceError(
                f"A new version of the minutes (version {version.number}) was published "
                "after you opened this page. Read it, then mark it approved if it is right."
            )
        if MinutesApproval.objects.filter(meeting=current, version=version).exists():
            raise GovernanceError("These minutes are already marked approved.")
        approval = MinutesApproval.objects.create(
            meeting=current,
            document=document,
            version=version,
            approved_on=approved_on,
            note=single_line(note)[:200],
            recorded_by=None if actor is SYSTEM else actor,
        )
    record_event(
        "meeting.minutes_approved",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=meeting,
        metadata={"document_id": document.pk, "version": version.number},
    )
    return approval


def record_attendance(meeting, person, *, present=True, by_proxy=False, actor, request=None):
    require(actor, "meeting.manage")
    Attendance.objects.unscoped("record attendance: attendance").update_or_create(
        meeting=meeting, person=person, defaults={"present": present, "by_proxy": by_proxy}
    )
    record_event(
        "meeting.attendance",
        actor=actor,
        request=request,
        target=meeting,
        metadata={"person_id": person.pk, "present": present},
    )


# --- Resolutions and policies --------------------------------------------------------


def next_resolution_number(year: int) -> str:
    count = Resolution.objects.filter(number__startswith=f"{year}-").count()
    return f"{year}-{count + 1:02d}"


def record_resolution(
    *,
    kind,
    title,
    text,
    adopted_on,
    votes_for=0,
    votes_against=0,
    abstentions=0,
    meeting=None,
    supersedes=None,
    citation="",
    actor,
    request=None,
) -> Resolution:
    require(actor, "resolution.record")
    if not single_line(title) or not text.strip():
        raise GovernanceError("A resolution needs a title and its text.")
    if adopted_on > timezone.localdate():
        raise GovernanceError("A resolution can't be adopted on a day still to come.")
    if supersedes is not None and adopted_on < supersedes.adopted_on:
        raise GovernanceError(
            f"Resolution {supersedes.number} was adopted later than this one, so this one can't "
            "replace it."
        )
    if supersedes is not None and supersedes.superseded_by.exists():
        raise GovernanceError("That resolution has already been superseded.")
    with transaction.atomic():
        if supersedes is not None:
            # Lock the old resolution so two can't supersede it at once (D10);
            # the unique constraint is the backstop. Resolutions are
            # append-only: an advisory lock, never a row lock (core.locks).
            lock(Resolution, supersedes.pk)
            if Resolution.objects.filter(supersedes=supersedes).exists():
                raise GovernanceError("That resolution has already been superseded.")
        resolution = Resolution.objects.create(
            number=next_resolution_number(adopted_on.year),
            kind=kind,
            title=single_line(title)[:200],
            text=text.strip(),
            adopted_on=adopted_on,
            meeting=meeting,
            votes_for=votes_for,
            votes_against=votes_against,
            abstentions=abstentions,
            supersedes=supersedes,
            citation=citation[:200],
            recorded_by=actor,
        )
        record_event(
            "resolution.recorded",
            actor=actor,
            request=request,
            target=resolution,
            metadata={
                "number": resolution.number,
                "kind": kind,
                "supersedes": supersedes.number if supersedes else None,
            },
        )
    return resolution


def in_force(queryset=None):
    queryset = queryset if queryset is not None else Resolution.objects.all()
    return queryset.filter(superseded_by__isnull=True)


# --- Read marks on resolutions and policies (0.60.0) -------------------------------------


def visible_resolutions(user):
    """The resolutions this login may see on Resolutions and policies (every
    public resolution for anyone with resolution.view; none otherwise)."""
    if not getattr(user, "is_authenticated", False) or not can(user, "resolution.view"):
        return Resolution.objects.none()
    return Resolution.objects.all()


def unread_resolutions(user):
    """This login's unread resolutions: in force, adopted on or after the day
    the login was created (an archive older than the login counts as read)
    and not marked read by this login. Per login: a co-owner's reads are
    their own. Empty in "View as a person" (a preview marks nothing and shows
    no one's reading)."""
    from core import preview
    from governance.models import ResolutionRead

    if preview.current_for(user) is not None:
        return Resolution.objects.none()
    since = timezone.localdate(user.date_joined) if user.is_authenticated else None
    rows = in_force(visible_resolutions(user))
    if since is not None:
        rows = rows.filter(adopted_on__gte=since)
    return rows.exclude(
        pk__in=ResolutionRead.objects.filter(user_id=user.pk).values("resolution_id")
    )


def unread_resolution_ids(user, request=None) -> frozenset[int]:
    """The ids of unread_resolutions(user), read once per request: the menu's
    count and the page's badges are this one set, so they always agree."""
    cached = getattr(request, "_unread_resolutions", None) if request is not None else None
    if cached is None:
        cached = frozenset(unread_resolutions(user).values_list("pk", flat=True))
        if request is not None:
            request._unread_resolutions = cached
    return cached


def mark_resolution_read(resolution: Resolution, user, request=None) -> None:
    """Marks one resolution read for this login (only one it may see; a
    second mark changes nothing). Not audited, like announcement reads."""
    from core import preview
    from governance.models import ResolutionRead

    if preview.current_for(user) is not None:
        return  # a preview marks nothing read (read-only)
    if not visible_resolutions(user).filter(pk=resolution.pk).exists():
        raise PermissionDenied("Not a resolution you can see.")
    try:
        with transaction.atomic():
            ResolutionRead.objects.create(resolution=resolution, user=user)
    except IntegrityError:
        pass
    if request is not None and hasattr(request, "_unread_resolutions"):
        del request._unread_resolutions


def mark_all_resolutions_read(user, request=None) -> int:
    """Marks every unread resolution of this login read; returns how many."""
    from core import preview
    from governance.models import ResolutionRead

    if preview.current_for(user) is not None:
        return 0
    ids = list(unread_resolutions(user).values_list("pk", flat=True))
    ResolutionRead.objects.bulk_create(
        [ResolutionRead(resolution_id=pk, user=user) for pk in ids], ignore_conflicts=True
    )
    if request is not None and hasattr(request, "_unread_resolutions"):
        del request._unread_resolutions
    return len(ids)


# --- Records requests -------------------------------------------------------------------


def _own_request(obj, actor):
    if actor is SYSTEM:
        return None
    person = Person.objects.unscoped("own request check").filter(user=actor).first()
    if person is None or person.pk != obj.requester_id:
        return "Only the person who made the request can withdraw it."
    return None


RECORDS = Workflow(
    "records_request",
    [
        Transition(
            "acknowledge", {"submitted"}, "in_progress", "records_request.manage", "Acknowledge"
        ),
        Transition(
            "fulfil",
            {"submitted", "in_progress"},
            "fulfilled",
            "records_request.manage",
            "Mark fulfilled",
            # 0.88.0: a note only when no document is shared
            # (take_records_step says how the records were provided).
        ),
        Transition(
            "deny",
            {"submitted", "in_progress"},
            "denied",
            "records_request.manage",
            "Deny (explain why)",
            note_required=True,
        ),
        Transition(
            "withdraw",
            {"submitted", "in_progress"},
            "withdrawn",
            "records_request.submit",
            "Withdraw",
            guard=_own_request,
        ),
    ],
    # The stage tracker (D99).
    stages=Stages(
        "governance.recordsrequest",
        [
            stage("Submitted", "submitted", who="The board or manager: acknowledge the request"),
            stage("In progress", "in_progress", who="The board or manager: provide the records"),
            stage("Fulfilled", "fulfilled"),
        ],
        [outcome("Denied", "denied"), outcome("Withdrawn", "withdrawn")],
        due=lambda obj: obj.due_on,
    ),
)


def _received(obj: RecordsRequest, actor) -> None:
    """A records request arrived: acknowledged by the portal when the board turned that on
    (D-ROUTINE-ANSWERS), then whoever provides the records is told."""
    from governance import routine_answers

    routine_answers.acknowledge(obj)
    _tell_records_staff(obj, actor)


def _tell_records_staff(obj: RecordsRequest, actor) -> None:
    """0.88.0 (owner 2026-12-08): whoever handles records requests is told
    one arrived, with the response deadline (68 Pa.C.S. § 5316); the board
    when no manager serves; never the requester's own household (D65) nor
    the person who made it from an email."""
    from core.dates import short_date
    from core.manager_routing import tell_who_must_act

    tell_who_must_act(
        "records_request.manage",
        obj,
        subject="Records request received",
        lines=[
            "An owner asked to inspect the association's records (68 Pa.C.S. § 5316).",
            f"Respond by {short_date(obj.due_on)}." if obj.due_on else "No deadline is set.",
            "What to do: "
            + ("acknowledge it, then provide" if obj.state == "submitted" else "provide")
            + " the records or explain a denial.",
        ],
        link=reverse("records_request_detail", args=[obj.pk]),
        area="Records",
        due=obj.due_on,
        exclude=actor,
    )


def submit_records_request(*, description: str, actor, request=None) -> RecordsRequest:
    require(actor, "records_request.submit")
    if not description.strip():
        raise GovernanceError("Describe the records you would like to see.")
    with system_access("submit records request"):
        person = Person.objects.get(user=actor)
    days = rule("records.response_days")
    due = timezone.localdate() + datetime.timedelta(days=days) if days else None
    obj = RecordsRequest.objects.create(
        requester=person, description=description.strip(), due_on=due
    )
    record_event(
        "records_request.submitted",
        actor=actor,
        request=request,
        target=obj,
        metadata={"due_on": due.isoformat() if due else None},
    )
    _received(obj, actor)
    return obj


def submit_records_request_for_owner(
    *, person: Person, description: str, actor, request=None
) -> RecordsRequest:
    """The board or the manager makes a records request from an email to the
    association (Inbox, "Make it a new item", 0.70.0) for an owner of a home
    today; the response deadline runs from now as for any request."""
    from core import conflicts
    from core.policy import roles_for

    require(actor, "records_request.manage")
    require(actor, "inbox.act")
    if not description.strip():
        raise GovernanceError("Describe the records they would like to see.")
    with system_access("records request for owner"):
        owner = Ownership.objects.active().filter(person=person).exists()
    if not owner:
        raise GovernanceError("Only an owner of a home can ask to inspect the records.")
    if roles_for(actor).person_id == person.pk or conflicts.shares_a_home(actor, person):
        conflicts.audit_refusal(actor, person, area="Inbox", action="new_item")
        raise GovernanceError(
            "This email is about your own home, so you can't make it into an item. "
            "Another board member will need to do it."
        )
    conflicts.record_own_step(
        actor, person, area="Inbox", action="new_item", request=request, household=True
    )
    days = rule("records.response_days")
    due = timezone.localdate() + datetime.timedelta(days=days) if days else None
    obj = RecordsRequest.objects.create(
        requester=person, description=description.strip(), due_on=due
    )
    record_event(
        "records_request.submitted",
        actor=actor,
        request=request,
        target=obj,
        metadata={"due_on": due.isoformat() if due else None},
    )
    _received(obj, actor)
    return obj


# --- Records requests: documents shared, the steps and the requester's emails (0.88.0) ---
#
# Owner 2026-12-08: "A records request should allow the board to link to a
# document in the portal, and that link be shared with the homeowner." Only a
# document the requester may already open is offered (the library's own
# scoping, Document.objects.for_user); a board-only document is never shared
# this way (widening one person's access is a policy decision, asked of the
# owner in the 0.88.0 hand-back). The § 5316 clock is unchanged.

RECORDS_OPEN = ("submitted", "in_progress")


def _requester_user(obj: RecordsRequest):
    with system_access("records request: requester login"):
        person = Person.objects.select_related("user").get(pk=obj.requester_id)
    user = person.user
    return user if user is not None and user.is_active else None


def documents_requester_may_open(obj: RecordsRequest):
    """The library documents the requester may open today: through their own
    login's scoping, or (no login) the owner-wide documents only."""
    from community.models import RoleAssignment
    from documents.models import Document, Visibility

    # 0.88.0 review R-L2: someone with no current home and no role (a former
    # owner, say) is offered nothing; the board answers them another way.
    with system_access("records request: requester still current"):
        current = (
            Ownership.objects.active().filter(person_id=obj.requester_id).exists()
            or RoleAssignment.objects.active().filter(person_id=obj.requester_id).exists()
        )
    if not current:
        return Document.objects.unscoped("records request: nothing to offer").none()
    user = _requester_user(obj)
    if user is not None:
        return Document.objects.for_user(user)
    with system_access("records request: owner-wide documents"):
        return Document.objects.filter(
            visibility=Visibility.OWNERS, archived=False, current_version__isnull=False
        )


def shared_document_ids(obj: RecordsRequest) -> list[int]:
    """The documents shared with this request now (each one's latest row is
    "linked"), in the order first shared."""
    from documents.models import RecordsRequestDocument as Link

    latest: dict[int, str] = {}
    for doc_id, action in Link.objects.filter(records_request_id=obj.pk).values_list(
        "document_id", "action"
    ):
        latest.pop(doc_id, None)
        latest[doc_id] = action
    return [pk for pk, action in latest.items() if action == Link.LINKED]


def shared_documents(obj: RecordsRequest, viewer) -> list:
    """The shared documents ``viewer`` may open (their own scoping: a
    document later archived or narrowed drops out for the requester)."""
    from documents.models import Document

    ids = shared_document_ids(obj)
    if not ids:
        return []
    rows = {d.pk: d for d in Document.objects.for_user(viewer).filter(pk__in=ids)}
    return [rows[pk] for pk in ids if pk in rows]


def shareable_documents(obj: RecordsRequest, actor) -> list:
    """Documents the board may share with this request: ones the requester
    may open and the actor may open, not shared already."""
    from documents.models import Document

    if not can(actor, "records_request.manage") or obj.state not in RECORDS_OPEN:
        return []
    taken = set(shared_document_ids(obj))
    theirs = documents_requester_may_open(obj).exclude(pk__in=taken).values_list("pk", flat=True)
    return list(
        Document.objects.for_user(actor).filter(pk__in=list(theirs)).order_by("category", "title")
    )


def _records_share_check(obj: RecordsRequest, actor, request, action: str) -> None:
    from core import conflicts

    require(actor, "records_request.manage")
    conflicts.refuse(
        actor, obj, area="records_request", action=action, request=request, error=GovernanceError
    )


def _lock_open(obj: RecordsRequest) -> RecordsRequest:
    locked = RecordsRequest.objects.unscoped("share: lock").select_for_update().get(pk=obj.pk)
    if locked.state not in RECORDS_OPEN:
        raise GovernanceError("Documents can be shared only while the request is open.")
    return locked


def share_document(obj: RecordsRequest, document, *, actor, request=None) -> None:
    """Share a portal document with the request (board or manager, never on
    one's own household's request, D65)."""
    from documents.models import RecordsRequestDocument as Link

    _records_share_check(obj, actor, request, "share_document")
    with transaction.atomic():
        obj = _lock_open(obj)
        if document.pk not in {d.pk for d in shareable_documents(obj, actor)}:
            raise GovernanceError(
                "Only a document the person who asked can already open can be shared here."
            )
        Link.objects.create(records_request=obj, document=document, action=Link.LINKED, by=actor)
        record_event(
            "records_request.document_shared",
            actor=actor,
            request=request,
            target=obj,
            metadata={"object_id": obj.pk, "document_id": document.pk},
        )


def unshare_document(obj: RecordsRequest, document_id: int, *, actor, request=None) -> None:
    """Take a shared document back (a new "removed" row; the first stays)."""
    from documents.models import Document
    from documents.models import RecordsRequestDocument as Link

    _records_share_check(obj, actor, request, "unshare_document")
    with transaction.atomic():
        obj = _lock_open(obj)
        if document_id not in shared_document_ids(obj):
            raise GovernanceError("That document is not shared with this request.")
        with system_access("records request: document taken back"):
            document = Document.objects.get(pk=document_id)
        Link.objects.create(records_request=obj, document=document, action=Link.REMOVED, by=actor)
        record_event(
            "records_request.document_unshared",
            actor=actor,
            request=request,
            target=obj,
            metadata={"object_id": obj.pk, "document_id": document.pk},
        )


def take_records_step(
    obj: RecordsRequest, action: str, *, actor, note: str = "", request=None
) -> RecordsRequest:
    """One step of a records request (RECORDS) from its page, and the
    requester's email. "Mark fulfilled" needs a note only when no document is
    shared (say how the records were provided); "Deny" always needs the
    reason (RECORDS)."""
    if action != "fulfil":
        obj = RECORDS.apply(obj, action, actor=actor, note=note, request=request)
    else:
        # 0.88.0 review R-N1: the permission first, then the note check under
        # the request's lock (sharing takes the same lock), then the step.
        if actor is not SYSTEM:
            require(actor, "records_request.manage", request=request)
        with transaction.atomic():
            locked = (
                RecordsRequest.objects.unscoped("fulfil: lock").select_for_update().get(pk=obj.pk)
            )
            if not note.strip() and not shared_document_ids(locked):
                raise GovernanceError(
                    "Share the documents first, or say how the records were provided "
                    "(for example, inspected at the office on a date)."
                )
            obj = RECORDS.apply(locked, action, actor=actor, note=note, request=request)
    if action in ("acknowledge", "fulfil", "deny"):
        _tell_requester(obj, action, note)
    return obj


def _requester_emails(obj: RecordsRequest) -> list[str]:
    with system_access("records request: requester email"):
        person = Person.objects.select_related("user").get(pk=obj.requester_id)
    emails = set(community_services.notice_emails(person))
    if person.user is not None and person.user.is_active and person.user.email:
        emails.add(person.user.email)
    return sorted(emails)


def _tell_requester(obj: RecordsRequest, action: str, note: str) -> None:
    """The requester's email for a step: received, provided (with the shared
    documents' links), or denied (with the reason)."""
    from comms.notify import send_now
    from core.dates import short_date

    emails = _requester_emails(obj)
    if not emails:
        return
    base = settings.PORTAL_BASE_URL
    link = f"{base}{reverse('records_request_detail', args=[obj.pk])}"
    lines: list[str]
    if action == "acknowledge":
        subject = f"Records request #{obj.pk} received"
        lines = [
            f"The association is working on your records request #{obj.pk}.",
            (f"The response is due by {short_date(obj.due_on)}." if obj.due_on else ""),
        ]
        from governance import routine_answers

        found = routine_answers.offered(obj)  # when the portal acknowledged it
        if found:
            lines.append(routine_answers.offer_lines(found))
    elif action == "fulfil":
        subject = f"Records request #{obj.pk}: your records"
        lines = [f"Your records request #{obj.pk} has been fulfilled."]

        # 0.88.0 review R-L1: only documents the requester may still open
        # when the email goes (one archived or narrowed since is left out).
        with system_access("records request: fulfilled email"):
            docs = {
                d.pk: d
                for d in documents_requester_may_open(obj).filter(pk__in=shared_document_ids(obj))
            }
        shared = [docs[pk] for pk in shared_document_ids(obj) if pk in docs]
        if shared:
            lines.append("The documents shared with you (sign in to open them):")
            lines.append(
                "\n".join(
                    f"- {d.title}: {base}{reverse('document_detail', args=[d.pk])}" for d in shared
                )
            )
        if note.strip():
            lines.append(f"Note from the association: {note.strip()}")
    else:
        subject = f"Records request #{obj.pk}: not provided"
        lines = [
            f"The association has denied your records request #{obj.pk}.",
            f"The reason given: {note.strip()}",
        ]
    lines.append(f"Your request:\n{link}")
    body = "\n\n".join([line for line in lines if line] + [f"-- \n{settings.SITE_NAME}"])
    send_now(emails, subject=f"[{short_name()}] {subject}"[:200], body=body)


def requester_homes(person_ids) -> dict[int, list]:
    """person id -> the homes they own today (labels in lot order): who a
    records request comes from, for the board side only (owner 2026-12-08)."""
    from community.models import Ownership

    ids = {pk for pk in person_ids if pk}
    out: dict[int, list] = {}
    if not ids:
        return out
    with system_access("records request: requester's home"):
        rows = (
            Ownership.objects.active()
            .filter(person_id__in=ids)
            .select_related("lot")
            .order_by("lot__number")
        )
        for row in rows:
            homes = out.setdefault(row.person_id, [])
            if row.lot not in homes:
                homes.append(row.lot)
    return out


def my_records_requests(user):
    """The person's own records requests, newest first: the records requests
    section of My requests (D95). Scoped like the list page; a board member
    sees only their own here, never everyone's."""
    from core.scoping import own_records

    if not can(user, "records_request.submit"):
        return RecordsRequest.objects.none()
    rows = RecordsRequest.objects.for_user(user)
    if can(user, "records_request.manage"):
        rows = own_records(rows, user)
    return rows.select_related("requester")


def create_vote(
    *,
    title,
    kind,
    options: list[str],
    description="",
    secret=False,
    opens_at=None,
    closes_at=None,
    meeting=None,
    amends_bylaws=False,
    vote_type="general",
    actor,
    request=None,
) -> Vote:
    """A draft formal vote. Its window (opens_at, closes_at) may be set now
    and is required when it opens (D61). ``vote_type`` picks the threshold
    (G-02, governance/vote_types.py); a vote that amends the Bylaws is of the
    Bylaws type and the other way round."""
    from governance import vote_types

    require(actor, "vote.manage")
    vote_type = vote_type or vote_types.GENERAL
    if vote_type not in vote_types.LABELS:
        raise GovernanceError("Choose the type of vote.")
    if amends_bylaws and vote_type == vote_types.GENERAL:
        vote_type = vote_types.BYLAWS
    if amends_bylaws and vote_type != vote_types.BYLAWS:
        raise GovernanceError("A vote that amends the Bylaws is of the type Amend the Bylaws.")
    amends_bylaws = vote_type == vote_types.BYLAWS
    options = [o.strip() for o in options if o and o.strip()]
    if kind == VoteKind.INFORMAL:
        # Owner decision 2026-11-26: informal polls are one-question surveys.
        raise GovernanceError("Informal polls are now surveys: create a survey instead.")
    if kind not in VoteKind.values or not single_line(title):
        raise GovernanceError("A vote needs a title and a type.")
    if meeting is not None and (
        meeting.kind not in (MeetingKind.ANNUAL, MeetingKind.SPECIAL)
        or meeting.status != MeetingStatus.SCHEDULED
    ):
        raise GovernanceError("A vote can belong only to a coming owners' meeting.")
    if len(options) < 2 or len(set(options)) != len(options):
        raise GovernanceError("Give at least two different options.")
    if opens_at and closes_at and closes_at <= opens_at:
        raise GovernanceError("Voting must close after it opens.")
    # 0.103 review BUG-005: a matter with its own threshold is never filed as
    # General (owner 2026-12-12); 0.105.0 EXP-004: nor under another type.
    refused = vote_types.wording_refusal(vote_type, title, description)
    if refused:
        raise GovernanceError(refused)
    if vote_type in vote_types.AT_MEETING and meeting is None:
        # § 5306(a)(6)(ii): "only at a scheduled meeting"; § 5303(f); Declaration § 13.1
        what = vote_types.LABELS[vote_type]
        raise GovernanceError(
            f"A vote to {what[0].lower()}{what[1:]} is taken only at a scheduled owners' "
            "meeting: choose the meeting."
        )
    with transaction.atomic():
        vote = Vote.objects.create(
            title=single_line(title)[:200],
            kind=kind,
            description=description,
            secret=secret,
            opens_at=opens_at,
            closes_at=closes_at,
            meeting=meeting,
            amends_bylaws=bool(amends_bylaws),
            vote_type=vote_type,
            created_by=actor,
        )
        for i, label in enumerate(options):
            VoteOption.objects.create(vote=vote, label=label[:200], position=i)
        record_event(
            "vote.created",
            actor=actor,
            request=request,
            target=vote,
            metadata={"kind": kind, "options": len(options), "vote_type": vote_type},
        )
    return vote


def open_vote(vote: Vote, *, opens_at=None, closes_at=None, actor, request=None) -> Vote:
    """Open a draft vote. A formal vote needs its window: an opening time
    (now, or later) and a closing time at least ``vote.min_open_days``
    after it (D61); it closes by itself then."""
    from governance import window

    require(actor, "vote.manage")
    if vote.status != VoteStatus.DRAFT:
        raise GovernanceError("Only a draft vote can be opened.")
    now = timezone.now()
    fields = {"status": VoteStatus.OPEN, "opened_at": now}
    opens_at = opens_at or vote.opens_at
    closes_at = closes_at or vote.closes_at
    if vote.kind == VoteKind.FORMAL or closes_at:
        try:
            start = window.check_window(opens_at, closes_at, now=now)
        except window.WindowError as exc:
            raise GovernanceError(str(exc)) from exc
        fields.update(opens_at=start, closes_at=closes_at)
    from governance import statute_rules

    try:  # amendments and removals belong to a noticed meeting; a rejection to its 30 days
        statute_rules.check_amendment_vote(vote, closes_at)
        statute_rules.check_rejection_window(vote, closes_at)
    except statute_rules.StatuteError as exc:
        raise GovernanceError(str(exc)) from exc
    if vote.kind == VoteKind.FORMAL:
        from governance import vote_types

        quorum, q_cite = rule_with_citation("vote.quorum_percent")
        # G-02: the share and its basis for this type of vote.
        passing, basis, p_cite = vote_types.threshold(vote.vote_type)
        if quorum is None or passing is None:
            raise GovernanceError(
                "Set the quorum and pass rules (with citations) in "
                "Community settings before opening a formal vote."
            )
        # D175 (owner 2026-12-07): homes with no owner are not counted,
        # fixed when the vote opens (never recounted).
        from community import owned_homes

        eligible = owned_homes.counted_homes()
        fields.update(
            quorum_percent=quorum,
            pass_percent=passing,
            pass_two_thirds=vote_types.is_two_thirds(vote.vote_type, int(passing)),
            threshold_basis=basis,
            eligible_lots=eligible,
            homes_not_counted=owned_homes.uncounted_homes(),
            rules_citation=f"Quorum: {q_cite or 'no citation'}; pass: {p_cite or 'no citation'}",
        )
    from governance import vote_documents

    # Together: a vote never opens without the documents it lists.
    with vote_documents.opened_whole(vote):
        if not Vote.objects.filter(pk=vote.pk, status=VoteStatus.DRAFT).update(**fields):
            raise GovernanceError("Only a draft vote can be opened.")
        record_event(
            "vote.opened",
            actor=actor,
            request=request,
            target=vote,
            metadata={"kind": vote.kind, "open_days": _open_days(fields)},
        )
        vote.refresh_from_db()
        try:
            vote_documents.freeze(vote)  # D120: what voters see is fixed now
        except vote_documents.VoteDocumentError as exc:
            raise GovernanceError(str(exc)) from exc
    if vote.kind == VoteKind.FORMAL and not statute_rules.on_amendment_ballot(vote):
        # A question of an amendment ballot: the ballot sends one email per
        # owner and one letter per home for all its questions (amendments.py).
        from governance import ballot_links

        ballot_links.issue(vote)  # personal, single-use, signed-in links (D24)
        from governance import paper_voting

        paper_voting.prepare(vote, actor=actor)  # homes no ballot email reaches (0.60.0)
    return vote


def _open_days(fields) -> int | None:
    if fields.get("closes_at") and fields.get("opens_at"):
        return (fields["closes_at"] - fields["opens_at"]).days
    return None


def close_vote(
    vote: Vote, *, actor, reason: str = "", at_deadline: bool = False, request=None
) -> Vote:
    """Close voting. SYSTEM closes at the deadline (the periodic task, D61);
    the board closes a formal vote before its deadline only when the rule
    ``vote.allow_early_close`` is on, with a reason."""
    from governance import window

    if actor is not SYSTEM:
        require(actor, "vote.manage")
        at_deadline = False
    with transaction.atomic():
        # Lock the vote so no ballot can slip in while it closes (review D3).
        locked = Vote.objects.select_for_update().get(pk=vote.pk)
        if locked.status != VoteStatus.OPEN:
            raise GovernanceError("Only an open vote can be closed.")
        if at_deadline:
            how = "deadline"
            if not window.past_deadline(locked):
                raise GovernanceError("The deadline has not passed.")
        elif actor is SYSTEM:
            how = "system"
        else:
            try:
                how = window.require_early_close(locked, reason)
            except window.WindowError as exc:
                raise GovernanceError(str(exc)) from exc
        Vote.objects.filter(pk=vote.pk).update(
            status=VoteStatus.CLOSED,
            closed_at=timezone.now(),
            closed_at_deadline=how == "deadline",
            early_close_reason=window.clean_reason(reason) if how == "early" else "",
        )
        if locked.secret:
            # Every pooled choice is written before anyone sees results (D56).
            from governance import mixing

            mixing.flush(mixing.VOTE, locked.pk, final=True)
    record_event(
        "vote.closed",
        actor=None if actor is SYSTEM else actor,
        request=request,
        target=vote,
        metadata={"how": how},
    )
    vote.refresh_from_db()
    # 0.90.0 (D195): a question a board meeting sent to owners: the result
    # returns to its agenda item (and so to the next minutes).
    from governance import live_chair

    live_chair.owner_vote_closed(vote)
    return vote


def ballot_choices_for(vote: Vote, user) -> dict:
    """What this user may still vote for: lots (formal) or themselves (informal).
    A formal vote of an owners' meeting: also the homes whose live proxy for
    that meeting names them, as in an election (``lot.by_proxy``)."""
    from core import policy

    may_cast = policy.can(user, "vote.cast")
    if vote.status != VoteStatus.OPEN or not (may_cast or vote.meeting_id):
        return {"can_vote": False, "lots": []}
    now = timezone.now()
    if vote.closes_at and vote.closes_at <= now:
        return {"can_vote": False, "lots": []}
    if vote.opens_at and now < vote.opens_at:
        return {"can_vote": False, "lots": []}
    roles = policy.roles_for(user)
    if vote.kind == VoteKind.INFORMAL:
        voted = (
            Ballot.objects.unscoped("ballot choices for: ballots")
            .filter(vote=vote, person_id=roles.person_id)
            .exists()
        )
        return {"can_vote": may_cast and not voted, "lots": []}
    own = set(roles.owned_lot_ids) if may_cast else set()
    held = _proxy_lot_ids(vote.meeting_id, roles.person_id) - own
    if not own | held:
        return {"can_vote": False, "lots": []}
    remaining = (own | held) - _voted_lots(vote, own | held)
    if not remaining:
        return {"can_vote": False, "lots": []}
    lots = _ballot_lots(remaining)
    for lot in lots:
        lot.by_proxy = lot.pk in held
    return {"can_vote": bool(lots), "lots": lots}


def _voted_lots(vote: Vote, lot_ids: set[int]) -> set[int]:
    """Which of these homes have voted. A page that is only read lists several open votes,
    and reads the homes' ballots on every vote once (D-SPEED-SHARED); casting always
    reads its own vote afresh."""
    ballots = Ballot.objects.unscoped("ballot choices for: ballots").filter(lot_id__in=lot_ids)
    if not request_cache.active():
        return set(ballots.filter(vote=vote).values_list("lot_id", flat=True))

    def read() -> dict[int, set[int]]:
        out: dict[int, set[int]] = {}
        for vote_id, lot_id in ballots.values_list("vote_id", "lot_id"):
            out.setdefault(vote_id, set()).add(lot_id)
        return out

    key = ",".join(str(pk) for pk in sorted(lot_ids))
    return request_cache.remember(f"votes.voted_lots:{key}", read).get(vote.pk, set())


def _ballot_lots(lot_ids: set[int]) -> list[Lot]:
    """The homes still to vote, each a copy of its own: the caller marks them for one vote."""

    def read() -> list[Lot]:
        with system_access("lots for ballot"):
            return list(Lot.objects.filter(pk__in=lot_ids))

    key = ",".join(str(pk) for pk in sorted(lot_ids))
    return [copy.copy(lot) for lot in request_cache.remember(f"votes.lots:{key}", read)]


def _proxy_lot_ids(meeting_id, person_id) -> set[int]:
    """The homes this person holds a live proxy for at the meeting."""
    if not meeting_id or not person_id:
        return set()
    from governance.elections import live_proxies
    from governance.models import Proxy

    with system_access("proxy lots"):
        return set(
            live_proxies(
                Proxy.objects.filter(meeting_id=meeting_id, holder_id=person_id)
            ).values_list("lot_id", flat=True)
        )


def _hold_proxy(meeting_id, lot_id, person_id) -> None:
    """Hold the proxy while its ballot is saved, so one revoked at that moment
    casts nothing (#765). Inside the ballot's transaction."""
    from governance.elections import live_proxies
    from governance.models import Proxy

    with system_access("cast ballot: the proxy"):
        held = list(
            Proxy.objects.select_for_update()
            .filter(meeting_id=meeting_id, lot_id=lot_id, holder_id=person_id)
            .order_by("pk")
        )
        live = live_proxies(Proxy.objects.filter(pk__in=[p.pk for p in held])).exists()
    if not live:
        raise GovernanceError("The proxy for that home is no longer in force.")


def require_may_cast(vote: Vote, actor) -> None:
    """An owner, or the holder of a proxy for the vote's meeting (who may be a
    board member without a home)."""
    if not can(actor, "vote.cast") and not ballot_choices_for(vote, actor)["lots"]:
        require(actor, "vote.cast")


def my_ballots(vote: Vote, user) -> list[Ballot]:
    """Ballots already cast that this person may be told about: their own
    (informal), or their lots' (formal). Never the choice on a secret vote,
    which the ballot row does not hold."""
    from core import policy

    roles = policy.roles_for(user)
    if vote.kind == VoteKind.INFORMAL:
        if not roles.person_id:
            return []
        return list(
            Ballot.objects.unscoped("my ballots: ballots").filter(
                vote=vote, person_id=roles.person_id, lot__isnull=True
            )
        )
    if not roles.owned_lot_ids:
        return []
    # Only ballots cast while this person has owned the lot: a buyer must not
    # see how the seller voted (review R2-001), also on the sale day itself
    # (Aikido #27: the day splits at the moment the transfer was recorded).
    from core.scoping import owned_at

    with system_access("my lots' ballots"):
        rows = (
            Ballot.objects.unscoped("my ballots: ballots")
            .filter(vote=vote, lot_id__in=roles.owned_lot_ids)
            .select_related("lot", "option")
            .order_by("lot__number")
        )
        return [b for b in rows if owned_at(roles, b.lot_id, b.cast_at)]


# --- One ballot per home, shared by its owners (0.60.0) ---------------------------------


def shared_home_note(lot) -> str:
    return (
        f"Your ballot counts for the whole home ({lot.label}). "
        "Your co-owners will see that the home has voted."
    )


def mark_shared_homes(lots) -> None:
    """Set ``lot.shared_note`` on each home with more than one current owner
    (the ballot page's warning and its confirm question); "" otherwise."""
    lots = list(lots)
    if not lots:
        return
    with system_access("co-owned homes"):
        rows = (
            Ownership.objects.active()
            .filter(lot_id__in=[lot.pk for lot in lots])
            .values_list("lot_id", "person_id")
        )
        owners: dict[int, set] = {}
        for lot_id, person_id in rows:
            owners.setdefault(lot_id, set()).add(person_id)
    for lot in lots:
        lot.shared_note = shared_home_note(lot) if len(owners.get(lot.pk, ())) > 1 else ""


def tell_co_owners(
    target, *, lot_id: int, actor, by_proxy: bool = False, paper_signer=None, cast_at=None
) -> int:
    """Email the home's other current owners (an active login with an email,
    never the one who cast) that the home has voted: who cast it and when,
    never the choice. Formal votes and elections only; through the normal
    mail path after the commit (test-system routing applies). Audit counts
    only. ``paper_signer``: a paper amendment ballot the teller counted
    (2026-12-18): the owner who signed it is named, never the teller, and
    ``cast_at`` is when it was received."""
    from comms.notify import send_now
    from governance.models import Election
    from governance.window import when

    with system_access("co-owners to tell"):
        lot = Lot.objects.get(pk=lot_id)
        rows = list(
            Ownership.objects.active()
            .filter(lot_id=lot_id)
            .exclude(person__user_id=actor.pk)
            .values_list("person__user__email", "person__user__is_active", "person_id")
        )
        caster = Person.objects.filter(user=actor).first()
    if paper_signer is not None:
        rows = [r for r in rows if r[2] != paper_signer.pk]
    emails = {email.strip() for email, active, _p in rows if active and (email or "").strip()}
    if not emails:
        return 0
    who = caster.display_name if caster is not None else "The holder of the home's proxy"
    if by_proxy and caster is not None:
        who += " (holding the home's proxy)"
    if paper_signer is not None:
        who = f"{paper_signer.display_name}, on a paper ballot"
    from governance.models_amendments import AmendmentBallot

    is_election = isinstance(target, Election)
    is_ballot = isinstance(target, AmendmentBallot)
    page = "election_detail" if is_election else "vote_detail"
    if is_ballot:
        page = "amendment_ballot"
    link = settings.PORTAL_BASE_URL + reverse(page, args=[target.pk])
    send_now(
        emails,
        subject=f"[{short_name()}] Your home has voted in {target.title}"[:200],
        body=(
            f"Your home ({lot.label}) has voted in {ended(target.title)}\n\n"
            f"- Cast by: {who}\n- When: {when(cast_at or timezone.now())}\n\n"
            "Each home has one ballot, so no other ballot can be cast for it. How the "
            "home voted is not shown here.\n\n"
            f"{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        about=("vote_cast", target.pk),
    )
    record_event(
        "vote.co_owners_told",
        actor=actor,
        target=target,
        metadata={
            "kind": "election" if is_election else ("amendment_ballot" if is_ballot else "vote"),
            "count": len(emails),
        },
    )
    return len(emails)


def cast_ballot(
    vote: Vote,
    *,
    option_id: int,
    lot_id: int | None = None,
    actor,
    request=None,
    tell: bool = True,
) -> Ballot:
    require_may_cast(vote, actor)
    from accounts.recovery import refuse_if_locked
    from core import policy

    refuse_if_locked(actor, "vote", GovernanceError)  # D58

    try:
        with transaction.atomic():
            # Re-read the vote under a row lock: a page loaded before the vote
            # closed must not be able to add a ballot afterwards (review D3).
            vote = Vote.objects.select_for_update().get(pk=vote.pk)
            choices = ballot_choices_for(vote, actor)
            if not choices["can_vote"]:
                raise GovernanceError(
                    "You cannot vote on this (already voted, closed, or not eligible)."
                )
            option = VoteOption.objects.filter(vote=vote, pk=option_id).first()
            if option is None:
                raise GovernanceError("Choose one of the options.")
            person_id = policy.roles_for(actor).person_id
            lot = None
            if vote.kind == VoteKind.FORMAL:
                lot = next((lot for lot in choices["lots"] if lot.pk == lot_id), None)
                if lot is None:
                    raise GovernanceError("Choose which of your homes this ballot is for.")
                if lot.by_proxy:
                    _hold_proxy(vote.meeting_id, lot.pk, person_id)
            ballot = Ballot.objects.unscoped("cast ballot: ballots").create(
                vote=vote,
                option=None if vote.secret else option,
                person_id=person_id,
                lot=lot,
                cast_by=actor,
                by_proxy=bool(lot is not None and lot.by_proxy),
            )
            if vote.secret:
                # Into the mixing pool, with nothing that links it to the
                # ballot; written to SecretChoice later, shuffled, in another
                # transaction (D56).
                from governance import mixing

                mixing.pool_vote_choice(vote, option.pk)
    except IntegrityError as exc:
        raise GovernanceError("A ballot was already cast for this home.") from exc
    # Secret ballots: the audit trail records that a ballot was cast, not the choice.
    record_event(
        "vote.ballot_cast",
        actor=actor,
        request=request,
        target=vote,
        metadata={"lot_id": lot.pk if lot else None, "by_proxy": ballot.by_proxy},
    )
    if lot is not None and tell:  # formal votes only, never informal polls
        # ``tell=False``: an amendment ballot tells the co-owners once for all
        # its questions (amendments.cast).
        tell_co_owners(vote, lot_id=lot.pk, actor=actor, by_proxy=ballot.by_proxy)
    return ballot


def homes_counted(vote: Vote) -> int:
    """The homes a formal vote is measured against: those with an owner when it
    opened (fixed then, D175), and any home that got its first owner since and
    voted, so a home never counts in the votes and not in the total."""
    base = vote.eligible_lots or 0
    if not base or not vote.homes_not_counted or vote.opened_at is None:
        return base
    voted = set(
        Ballot.objects.unscoped("homes counted: ballots")
        .filter(vote=vote, lot__isnull=False)
        .values_list("lot_id", flat=True)
    )
    return base + late_homes(voted, vote.opened_at, vote.homes_not_counted)


def late_homes(homes: set[int], opened_at, not_counted: int | None) -> int:
    """How many of these homes got their first owner after voting opened, at most
    the homes that were left out of the count then."""
    from community import owned_homes

    if not homes or not not_counted or opened_at is None:
        return 0
    return min(len(homes - owned_homes.owned_lot_ids_at(opened_at)), not_counted)


def is_against(label: str, vote_type: str = "") -> bool:
    """An option that says no to the question ("Against", "No"): when it leads,
    the owners voted the question down and nothing "passed". On a vote to reject
    the budget, "Reject" is the yes."""
    words = " ".join((label or "").lower().split()).rstrip(".!")
    if vote_type == "budget_rejection" and words in ("reject", "disapprove"):
        return False
    return words in (
        "against",
        "no",
        "oppose",
        "opposed",
        "reject",
        "disapprove",
    )


def results(vote: Vote) -> dict:
    """Counts per option. On a secret vote, choices still in the mixing pool
    (D56) are not in the rows while voting is open; ``pending`` says how
    many, and the outcome waits for them. Once the vote is closed (or past
    its closing time) anything pooled is written first, so final results
    always count every ballot."""
    source = SecretChoice if vote.secret else Ballot
    pending = 0
    if vote.secret:
        from governance import mixing

        mixing.settle_if_final(mixing.VOTE, vote)
        pending = mixing.pending_count(mixing.VOTE, vote.pk)
    rows = (
        Ballot.objects.unscoped("vote results: every ballot of this vote is counted")
        if source is Ballot
        else source.objects
    )
    counts = dict(
        rows.filter(vote=vote)
        .values_list("option")
        .annotate(n=Count("pk"))
        .values_list("option", "n")
    )
    total = sum(counts.values())
    rows = [
        {
            "option": o,
            "count": counts.get(o.pk, 0),
            "percent": round(100 * counts.get(o.pk, 0) / total, 1) if total else 0,
        }
        for o in vote.options.all()
    ]
    outcome = None
    if vote.kind == VoteKind.FORMAL and vote.eligible_lots and not pending:
        eligible = homes_counted(vote)
        turnout = round(100 * total / eligible, 1)
        # Exact integer comparisons, never rounded percentages (review D4).
        quorum_met = total * 100 >= (vote.quorum_percent or 0) * eligible
        top = max((r["count"] for r in rows), default=0)
        leaders = [r for r in rows if r["count"] == top and top > 0]
        # A tie has no leading option and passes nothing.
        leader = leaders[0] if len(leaders) == 1 else None
        # G-02: the share is of the ballots cast, or of every home that can vote.
        base = eligible if vote.threshold_basis == "all" else total
        passed = bool(
            quorum_met
            and leader
            and vote.pass_percent is not None
            and leader["count"] >= vote.votes_needed(base)
        )
        outcome = {
            "turnout": turnout,
            "quorum_met": quorum_met,
            "leading": leader["option"].label if leader else ("tie" if len(leaders) > 1 else None),
            "meets_threshold": passed,
            "voted_down": passed and is_against(leader["option"].label, vote.vote_type),
            "late_homes": eligible - vote.eligible_lots,
        }
    return {"rows": rows, "total": total, "outcome": outcome, "pending": pending}


def can_see_voters(vote: Vote, user) -> bool:
    return not vote.secret and can(user, "vote.manage")


# --- Committees (Milestone 3) -----------------------------------------------------------

from django.core.exceptions import PermissionDenied  # noqa: E402

from core import policy as _policy  # noqa: E402
from governance.models import (  # noqa: E402
    Committee,
    CommitteeMembership,
    CommitteeRole,
    CommitteeTopic,
)


def is_committee_member(user, committee) -> bool:
    if user is SYSTEM:
        return True
    return committee.pk in _policy.roles_for(user).committee_ids


def can_view_committee(user, committee) -> bool:
    return user is SYSTEM or can(user, "committee.view_all") or is_committee_member(user, committee)


def can_work_in_committee(user, committee) -> bool:
    """Post topics, add tasks and events: its members, and the board."""
    if user is SYSTEM:
        return True
    if not committee.active:
        return False
    return is_committee_member(user, committee) or can(user, "committee.manage")


def require_committee_member(user, committee) -> None:
    if not can_work_in_committee(user, committee):
        raise PermissionDenied("committee")


def committees_for(user):
    """Committees this person may open: all for the board, manager and
    auditor; their own for members."""
    if can(user, "committee.view_all"):
        return Committee.objects.all()
    return Committee.objects.filter(pk__in=_policy.roles_for(user).committee_ids)


def committees_public(*, actor) -> list[dict]:
    """Board and committees page: each active committee's name and purpose
    and its current members' names and roles (chair or member), nothing else,
    for everyone who sees the community pages."""
    require(actor, "board_committees.view")
    rows = []
    for committee in Committee.objects.filter(active=True):
        members = [
            {"name": m.person.display_name, "role": m.get_role_display()}
            for m in committee_members(committee)
        ]
        rows.append(
            {
                "committee": committee,
                "members": members,
                "can_open": can_view_committee(actor, committee),
            }
        )
    return rows


def create_committee(*, name: str, purpose: str = "", citation: str = "", actor, request=None):
    require(actor, "committee.manage")
    name = single_line(name)[:120]
    if not name:
        raise GovernanceError("A committee needs a name.")
    try:
        with transaction.atomic():
            committee = Committee.objects.create(
                name=name,
                purpose=purpose.strip(),
                citation=single_line(citation)[:200],
                created_by=actor,
            )
            from documents.services import committee_folder

            committee_folder(committee, actor=SYSTEM)
    except IntegrityError as exc:
        raise GovernanceError("A committee with that name already exists.") from exc
    record_event("committee.created", actor=actor, request=request, target=committee)
    return committee


def set_committee_active(committee, *, active: bool, actor, request=None):
    require(actor, "committee.manage")
    Committee.objects.filter(pk=committee.pk).update(active=active)
    committee.active = active
    record_event(
        "committee.retired" if not active else "committee.reactivated",
        actor=actor,
        request=request,
        target=committee,
    )
    return committee


def appoint_committee_member(
    committee, *, person, role: str = CommitteeRole.MEMBER, actor, request=None
):
    """The board appoints (no self-appointment). A committee has one chair:
    appointing a new chair makes the old one a member from today."""
    require(actor, "committee.manage")
    if role not in CommitteeRole.values:
        raise GovernanceError("Choose chair or member.")
    if not committee.active:
        raise GovernanceError("This committee is retired.")
    if actor is not SYSTEM and person.user_id == actor.pk:
        raise GovernanceError("Ask another board member to appoint you.")
    today_ = timezone.localdate()
    with transaction.atomic(), system_access("appoint committee member"):
        if not (
            Ownership.objects.active().filter(person=person).exists()
            or community_services.has_board_seat(person)
        ):
            raise GovernanceError("Committee members must be current owners or board members.")
        open_rows = CommitteeMembership.objects.filter(
            committee=committee, end_date__isnull=True
        ).select_for_update()
        if open_rows.filter(person=person).exists():
            raise GovernanceError("That person is already on this committee.")
        if role == CommitteeRole.CHAIR:
            for old in open_rows.filter(role=CommitteeRole.CHAIR):
                _end_membership(old, today_)
                CommitteeMembership.objects.create(
                    committee=committee,
                    person_id=old.person_id,
                    role=CommitteeRole.MEMBER,
                    start_date=today_,
                    appointed_by=None if actor is SYSTEM else actor,
                )
        membership = CommitteeMembership.objects.create(
            committee=committee,
            person=person,
            role=role,
            start_date=today_,
            appointed_by=None if actor is SYSTEM else actor,
        )
    record_event(
        "committee.member_appointed",
        actor=actor,
        request=request,
        target=committee,
        metadata={"person_id": person.pk, "role": role},
    )
    return membership


def _end_membership(membership, on) -> None:
    CommitteeMembership.objects.unscoped("end membership").filter(
        pk=membership.pk, end_date__isnull=True
    ).update(end_date=max(on, membership.start_date))
    _invalidate_roles()


def stands_in_open_election(person_id: int) -> bool:
    """Whether they are a candidate in an election whose results aren't certified yet."""
    from governance.models import Candidate, ElectionState

    return (
        Candidate.objects.unscoped("merge: candidates")
        .filter(person_id=person_id, withdrawn=False)
        .exclude(election__state=ElectionState.CERTIFIED)
        .exists()
    )


def move_memberships_for_merge(
    *, from_person_id: int, to_person_id: int, on, actor, only_ids=None
) -> list[tuple[int, int | None]]:
    """D-MERGE (owner 2026-12-02): ``community.merges`` moves a person's open
    committee memberships to another record of the same person (a merge, or
    its undo). Each open membership is ended on ``on`` and a new one opened
    for the other record from that day, unless it is already on that
    committee. ``only_ids``: just these memberships (an undo). Returns
    (old id, new id or None). The caller audits; never edits a row in place
    beyond ending it."""
    # Called inside a merge community.merges already authorized (first or
    # second approval); the board matrix narrows only the first (D170).
    require(actor, "person.merge", second=True)
    moved: list[tuple[int, int | None]] = []
    with system_access("merge: committee memberships"):
        rows = CommitteeMembership.objects.filter(person_id=from_person_id, end_date__isnull=True)
        if only_ids is not None:
            rows = rows.filter(pk__in=list(only_ids))
        for row in list(rows.order_by("pk")):
            _end_membership(row, on)
            already = CommitteeMembership.objects.filter(
                committee_id=row.committee_id, person_id=to_person_id, end_date__isnull=True
            ).exists()
            new = None
            if not already:
                new = CommitteeMembership.objects.create(
                    committee_id=row.committee_id,
                    person_id=to_person_id,
                    role=row.role,
                    start_date=max(on, row.start_date),
                    appointed_by=None if actor is SYSTEM else actor,
                )
            moved.append((row.pk, new.pk if new else None))
    return moved


def end_committee_membership(membership, *, actor, request=None):
    require(actor, "committee.manage")
    with system_access("end committee membership"):
        _end_membership(membership, timezone.localdate())
    record_event(
        "committee.member_ended",
        actor=actor,
        request=request,
        target=membership.committee,
        metadata={"person_id": membership.person_id, "role": membership.role},
    )


def committee_members(committee, on=None):
    """Current members (chair first), for the space and the directory."""
    with system_access("committee members"):
        return list(
            CommitteeMembership.objects.filter(committee=committee)
            .active(on)
            .select_related("person")
            .order_by("role", "person__display_name")
        )


def start_topic(committee, *, title: str, body: str, actor, request=None):
    require_committee_member(actor, committee)
    title = single_line(title)[:200]
    if not title or not body.strip():
        raise GovernanceError("A topic needs a title and a first message.")
    from comms import threads

    with transaction.atomic():
        topic = CommitteeTopic.objects.create(committee=committee, title=title, created_by=actor)
        record_event("committee.topic_started", actor=actor, request=request, target=committee)
        threads.post("committee_topic", topic, body=body, actor=actor, request=request)
    return topic


def add_committee_task(committee, *, title: str, due_date=None, assignee=None, actor, request=None):
    require_committee_member(actor, committee)
    from operations.services import create_committee_task

    return create_committee_task(
        committee_id=committee.pk,
        title=title,
        due_date=due_date,
        assignee=assignee,
        actor=actor,
        request=request,
    )


def close_committee_task(committee, task, *, status: str, actor, request=None):
    require_committee_member(actor, committee)
    from operations.services import close_committee_task as close

    return close(task, committee_id=committee.pk, status=status, actor=actor, request=request)


def committee_directory():
    """Active committees and their members' names, for the directory."""
    return [
        {
            "name": c.name,
            "purpose": c.purpose,
            "members": [
                {"name": m.person.display_name, "chair": m.role == CommitteeRole.CHAIR}
                for m in committee_members(c)
            ],
        }
        for c in Committee.objects.filter(active=True)
    ]


# --- Amendments in effect, for the help assistant's library (D-AMEND-RECORD) ---------------


def amendment_passages() -> list[dict]:
    """Each amended section as it reads now (community.assistant)."""
    from governance import amendment_record

    return amendment_record.library_passages()


def recorded_amendment_copy_ids() -> set[int]:
    """Recorded copies of amendments: the library reads the amendment, not the scan."""
    from governance import amendment_record

    return amendment_record.recorded_copy_ids()
