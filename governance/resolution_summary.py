"""The owners' daily summary (0.60.0, owner request): every board decision
owners may see reaches them, once.

Every path that ends in an owner-visible board decision records a numbered
``Resolution`` through ``services.record_resolution``: a resolution recorded
on Resolutions and policies, a written consent or board approval without a
meeting and a meeting vote (both ``agenda._close``), an outcome of an
executive session the board publishes (``agenda._public_outcome_resolutions``)
and an earlier written consent (``elections``). Private decisions get an
EX- number and are never a ``Resolution``, so they are named nowhere here.

Once a day each homeowner login (an owner or a contact on an account, with
an active login, an email and Resolutions and policies) gets at most one
email, "Resolutions passed on <date>", listing every item not told to it
yet:

* each resolution or policy recorded since the later of the recorded start
  and the login's creation, with number, title, kind, adoption date and its
  own link (``resolution_open``: opening it marks it read for that login);
* "Minutes of the <date> board meeting are published" for a meeting's first
  publication, and "The owner packet for ..." for a meeting's first owner
  packet, each with its link.

Nothing is sent on a day with nothing new. A person who chose the weekly
digest gets digest lines instead. ``DailySummaryLine`` is the send log (once
per item and login), so a re-run never repeats; the recorded start
(``DailySummaryRun`` with ``start``, written when the feature went live)
replaces any rolling window, so after the job did not run for days it still
sends everything since then. With the optional feature ``summary_paper``
on, owners who have no email get the day's items in one Paper mail batch.
Emails carry subject lines and links only, never a resolution's text.
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core import job_times
from core.scoping import system_access
from core.site_name import short_name

logger = logging.getLogger(__name__)


def start_at() -> datetime.datetime:
    """The recorded start (the migration writes it; the first run when it
    is somehow missing)."""
    from governance.models import DailySummaryRun

    first = DailySummaryRun.objects.filter(start=True).order_by("ran_at").first()
    if first is None:
        first = DailySummaryRun.objects.create(start=True)
    return first.ran_at


def recipients() -> list:
    """Active logins with an email that hold an owner or account-contact
    role and may open Resolutions and policies."""
    from accounts.models import User
    from core import policy

    out = []
    for user in User.objects.filter(is_active=True).exclude(email="").order_by("pk"):
        if not (policy.roles_for(user).groups & policy.ACCOUNT_VIEWERS):
            continue
        if policy.can(user, "resolution.view"):
            out.append(user)
    return out


def portal_host() -> str:
    """The portal's address as printed on letters (one rule: core.pdf)."""
    from core import pdf

    return pdf.portal_address()


def _day(value: datetime.date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _url(name: str, pk: int) -> str:
    return settings.PORTAL_BASE_URL + reverse(name, args=[pk])


def _meeting_day(meeting) -> str:
    return _day(timezone.localtime(meeting.starts_at).date())


def _meeting_noun(meeting) -> str:
    return meeting.get_kind_display().lower()


def open_link(resolution) -> str:
    return _url("resolution_open", resolution.pk)


class Item:
    """One line of a summary."""

    def __init__(self, kind, object_id, *, line, link, digest, adopted_on=None):
        self.kind, self.object_id = kind, object_id
        self.line, self.link, self.digest = line, link, digest
        self.adopted_on = adopted_on


def _resolution_items(rows) -> list[Item]:
    from governance.models import SummaryKind

    return [
        Item(
            SummaryKind.RESOLUTION,
            r.pk,
            line=f"{r.number} {r.title} ({r.get_kind_display()}, adopted {_day(r.adopted_on)})",
            link=open_link(r),
            digest=f"Resolution {r.number} passed: {r.title}",
            adopted_on=r.adopted_on,
        )
        for r in rows
    ]


def _minutes_items(pubs) -> list[Item]:
    from governance.models import SummaryKind

    out = []
    for pub in pubs:
        m = pub.meeting
        text = f"Minutes of the {_meeting_day(m)} {_meeting_noun(m)} are published"
        out.append(
            Item(
                SummaryKind.MINUTES,
                m.pk,
                line=text,
                link=_url("meetings_archive_meeting", m.pk),
                digest=text,
            )
        )
    return out


def _packet_items(packets) -> list[Item]:
    from governance.models import SummaryKind

    out = []
    for packet in packets:
        m = packet.meeting
        text = f"The owner packet for the {_meeting_day(m)} {_meeting_noun(m)} is ready"
        out.append(
            Item(
                SummaryKind.PACKET,
                m.pk,
                line=text,
                link=_url("meeting_detail", m.pk),
                digest=text,
            )
        )
    return out


def _new_resolutions(since):
    from governance.models import Resolution

    return Resolution.objects.filter(recorded_at__gte=since).order_by("adopted_on", "number")


def _new_publications(since):
    """Each meeting's first publication (a republished correction is on the
    archive page, not announced again)."""
    from governance.models import MeetingKind, MeetingPublication

    return (
        MeetingPublication.objects.filter(number=1, published_at__gte=since)
        .exclude(meeting__kind=MeetingKind.EXECUTIVE)
        .select_related("meeting")
        .order_by("published_at", "pk")
    )


def _new_packets(since):
    """Each meeting's first owner packet."""
    from governance.models import MeetingKind, MeetingPacket, PacketVariant

    seen, out = set(), []
    rows = (
        MeetingPacket.objects.filter(variant=PacketVariant.OWNER, built_at__gte=since)
        .exclude(meeting__kind=MeetingKind.EXECUTIVE)
        .select_related("meeting")
        .order_by("built_at", "pk")
    )
    for packet in rows:
        if packet.meeting_id not in seen:
            seen.add(packet.meeting_id)
            out.append(packet)
    return out


def due_for(user, now=None) -> list[Item]:
    """What this login's next summary lists: items since the later of the
    recorded start and the login's creation, that it may see and was not
    told yet."""
    from core import policy
    from documents.models import Document
    from governance.models import DailySummaryLine, Meeting, SummaryKind
    from governance.services import visible_resolutions

    since = max(start_at(), user.date_joined)
    told = {
        (k, o)
        for k, o in DailySummaryLine.objects.filter(user_id=user.pk).values_list(
            "kind", "object_id"
        )
    }
    visible = visible_resolutions(user)
    rows = [
        r
        for r in _new_resolutions(since).filter(pk__in=visible.values("pk"))
        if (SummaryKind.RESOLUTION, r.pk) not in told
    ]
    items = _resolution_items(rows)
    meetings = set(Meeting.objects.for_user(user).values_list("pk", flat=True))
    if policy.can(user, "meetings.archive"):
        pubs = [
            p
            for p in _new_publications(since)
            if p.meeting_id in meetings and (SummaryKind.MINUTES, p.meeting_id) not in told
        ]
        items += _minutes_items(pubs)
    docs = Document.objects.for_user(user)
    packets = [
        p
        for p in _new_packets(since)
        if p.meeting_id in meetings
        and (SummaryKind.PACKET, p.meeting_id) not in told
        and docs.filter(pk=p.document_id).exists()
    ]
    return items + _packet_items(packets)


def subject_for(items) -> str:
    """ "Resolutions passed on Dec 1, 2026" (the first and last day when
    they were adopted on different days); "Board news" when only minutes or
    packets are new."""
    days = sorted({i.adopted_on for i in items if i.adopted_on})
    if not days:
        return f"[{short_name()}] Board meeting records published"
    count = sum(1 for i in items if i.adopted_on)
    noun = "Resolution" if count == 1 else "Resolutions"
    first, last = _day(days[0]), _day(days[-1])
    when = f"on {first}" if len(days) == 1 else f"from {first} to {last}"
    return f"[{short_name()}] {noun} passed {when}"


def body_for(items) -> str:
    lines = "\n".join(f"- {i.line}\n  {i.link}" for i in items)
    return (
        f"Here is the latest news from the board of {settings.SITE_NAME}. Each link opens the "
        f"item online (sign in first):\n\n{lines}\n\n"
        "You can always find every resolution and policy in force under Resolutions and "
        "policies on our website.\n\n"
        f"-- \n{settings.SITE_NAME}"
    )


def send_summary(user, *, now=None) -> str:
    """Tell one login about its due items: "email", "digest" or "" (nothing
    due). The send log rows and the email go together: an email that fails
    rolls its rows back, so the retry sends it again."""
    from comms import notify
    from governance.models import DailySummaryLine, SummaryVia

    items = due_for(user, now)
    if not items:
        return ""
    today = timezone.localdate(now or timezone.now())
    via = SummaryVia.DIGEST if notify.wants_weekly_digest(user) else SummaryVia.EMAIL
    try:
        with transaction.atomic():
            for i in items:
                DailySummaryLine.objects.create(
                    user=user, kind=i.kind, object_id=i.object_id, sent_on=today, via=via
                )
            if via == SummaryVia.DIGEST:
                for i in items:
                    notify.hold_for_weekly_digest(user, subject=i.digest, link=i.link)
            else:
                send_mail(subject_for(items), body_for(items), None, [user.email])
    except IntegrityError:
        return ""  # another run told this login first
    return str(via)


# --- Paper (optional feature "summary_paper") -----------------------------------------


def _paper_items(since) -> list:
    """Items not yet put in a paper batch, with who acted on each (the
    batch is recorded in their name)."""
    from governance.models import DailySummaryPaper, SummaryKind

    done = set(DailySummaryPaper.objects.values_list("kind", "object_id"))
    rows = [r for r in _new_resolutions(since) if (SummaryKind.RESOLUTION, r.pk) not in done]
    out = [(i, r.recorded_by) for i, r in zip(_resolution_items(rows), rows, strict=True)]
    pubs = [p for p in _new_publications(since) if (SummaryKind.MINUTES, p.meeting_id) not in done]
    out += [(i, p.published_by) for i, p in zip(_minutes_items(pubs), pubs, strict=True)]
    return out


def _paper_groups(emailed_people: set[int]) -> list[dict]:
    """Paper mail letters for owners who have no email (nobody who got the
    summary by email or digest)."""
    from comms import papermail

    out = []
    for g in papermail.who_gets_paper(everyone=True):
        keep = [k for k, pid in enumerate(g["people"]) if pid not in emailed_people]
        if keep:
            out.append(
                {
                    **g,
                    "people": [g["people"][k] for k in keep],
                    "names": [g["names"][k] for k in keep],
                }
            )
    return out


def send_paper(emailed_people: set[int], *, now=None) -> int:
    """One Paper mail batch with the day's items for owners without email;
    returns the letters prepared."""
    from core import features

    if not features.enabled("summary_paper"):
        return 0
    items = _paper_items(start_at())
    if not items:
        return 0
    groups = _paper_groups(emailed_people)
    # A home with no address anywhere can't be mailed: it does not hold up the others.
    unaddressed = [g for g in groups if not (g.get("address") or "").strip()]
    if unaddressed:
        logger.warning("daily_summary.paper_no_address", extra={"homes": len(unaddressed)})
        groups = [g for g in groups if g not in unaddressed]
    if not groups:
        return 0
    today = timezone.localdate(now or timezone.now())
    return sum(_send_paper_batch(batch, groups, today) for batch in _paper_batches(items))


def _paper_body(items) -> str:
    # Owner wording rule: where to read them, and nothing more.
    lines = "\n".join(f"- {i.line}" for i, _who in items)
    return (
        f"The board recorded the following:\n\n{lines}\n\n"
        f"They are on the owner portal at {portal_host()}, under Resolutions and policies."
    )


def _paper_batches(items) -> list[list]:
    """The items split so that each letter keeps within Paper mail's length."""
    from comms import papermail

    out: list[list] = []
    for item in items:
        if out and len(_paper_body([*out[-1], item])) <= papermail.MAX_BODY:
            out[-1].append(item)
        else:
            out.append([item])
    return out


def _send_paper_batch(items, groups, today) -> int:
    from comms import papermail

    actor = items[-1][1]
    body = _paper_body(items)
    try:
        with transaction.atomic():
            mailing = papermail.create_mailing(
                actor=actor,
                defaults=papermail.source_defaults(),
                subject=subject_for([i for i, _who in items]).removeprefix(f"[{short_name()}] "),
                body=body,
                groups=groups,
            )
            _paper_log(items, mailing, today)
    except (PermissionDenied, papermail.PaperMailError):
        # The board member it would be recorded for may no longer print
        # mail: the items wait for the next run (counts only in the log).
        logger.warning("daily_summary.paper_skipped", extra={"items": len(items)})
        return 0
    return mailing.letters_count


def _paper_log(items, mailing, today) -> None:
    from governance.models import DailySummaryPaper

    for i, _who in items:
        DailySummaryPaper.objects.create(
            kind=i.kind,
            object_id=i.object_id,
            mailing_id=mailing.pk,
            letters=mailing.letters_count,
            sent_on=today,
        )


def send_summaries(now=None) -> dict:
    """The day's summaries: one per login with something due, then the
    paper batch when that is on. Every run is logged with its counts."""
    from community.models import Person
    from governance.models import DailySummaryRun

    out = {"email": 0, "digest": 0, "paper": 0}
    emailed: set[int] = set()
    with system_access("daily summary"):
        start_at()
        for user in recipients():
            how = send_summary(user, now=now)
            if how:
                out[how] += 1
            emailed.add(user.pk)
        people = set(Person.objects.filter(user_id__in=emailed).values_list("pk", flat=True))
        out["paper"] = send_paper(people, now=now)
        DailySummaryRun.objects.create(
            emails=out["email"], digests=out["digest"], letters=out["paper"]
        )
    return out


# --- The board's "Owners told" line ---------------------------------------------------


def told_status(resolutions, *, now=None) -> dict[int, str]:
    """resolution id -> the board's line on Resolutions and policies: when
    owners were told and how many, or when they will be."""
    from django.db.models import Count, Min, Q

    from core import features
    from governance.models import DailySummaryLine, DailySummaryPaper, DailySummaryRun, SummaryKind

    ids = [r.pk for r in resolutions]
    if not ids:
        return {}
    now = now or timezone.now()
    start = start_at()
    sent = {
        row["object_id"]: row
        for row in DailySummaryLine.objects.filter(kind=SummaryKind.RESOLUTION, object_id__in=ids)
        .values("object_id")
        .annotate(
            first=Min("sent_on"),
            emails=Count("pk", filter=Q(via="email")),
            digests=Count("pk", filter=Q(via="digest")),
        )
    }
    paper = dict(
        DailySummaryPaper.objects.filter(
            kind=SummaryKind.RESOLUTION, object_id__in=ids
        ).values_list("object_id", "letters")
    )
    paper_on = features.enabled("summary_paper")
    last_run = DailySummaryRun.objects.filter(start=False).order_by("-ran_at").first()
    local = timezone.localtime(now)
    run_at = job_times.time_of("resolution_summary", local.date())
    day = "this" if local.time() < run_at else "tomorrow"
    if day == "tomorrow":
        run_at = job_times.time_of("resolution_summary", local.date() + datetime.timedelta(days=1))
    part = "morning" if run_at.hour < 12 else "afternoon" if run_at.hour < 17 else "evening"
    when = f"{day} {part}"
    out = {}
    for r in resolutions:
        row = sent.get(r.pk)
        if r.recorded_at < start:
            out[r.pk] = "Recorded before the daily summary started: not emailed."
            continue
        letters = paper.get(r.pk)
        if row is None and last_run is not None and last_run.ran_at > r.recorded_at:
            out[r.pk] = (
                f"Summary ran {_day(timezone.localdate(last_run.ran_at))}: no homeowner login "
                f"to email" + (f"; paper {letters}." if letters is not None else ".")
            )
            continue
        if row is None:
            out[r.pk] = f"Not yet told: goes out {when}" + (
                "." if paper_on else " (no paper copies: owners without email are not sent one)."
            )
            continue
        paper_text = (
            f"paper {letters}"
            if letters is not None
            else ("paper 0" if paper_on else "no paper copies (off)")
        )
        out[r.pk] = (
            f"Owners told: {_day(row['first'])} (summary email to {row['emails']} "
            f"login{'s' if row['emails'] != 1 else ''}, digest {row['digests']}, {paper_text})"
        )
    return out
