from __future__ import annotations

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import Announcement, AnnouncementRead, Audience, Event
from core.policy import require
from core.text import single_line


class CommsError(ValueError):
    pass


def publish_announcement(
    *,
    title: str,
    body: str,
    audience: str = Audience.MEMBERS,
    urgent: bool = False,
    expires_at=None,
    actor,
    request=None,
    communication=None,
    volunteer_activity=None,
    attachment=None,
) -> Announcement:
    """Publish an announcement. ``expires_at`` (optional, a date or a
    datetime after now; a date means the end of that day) takes it off the
    dashboard then; it is set here only, as announcements are never edited.
    ``communication``: the approved owner communication it comes from (an
    announcement also mailed, 0.83.0): the layer emails the email homes the
    full text, so the usual link email is not sent. ``attachment``: a PDF that goes
    with it (``documents.mail_attachments``)."""
    require(actor, "announcement.publish")
    if not single_line(title) or not body.strip():
        raise CommsError("An announcement needs a title and a message.")
    if audience not in (Audience.MEMBERS, Audience.BOARD):
        raise CommsError("Unknown audience.")
    expires_at = _expiry(expires_at)
    with transaction.atomic():
        announcement = Announcement.objects.create(
            title=single_line(title)[:200],
            body=body.strip(),
            audience=audience,
            urgent=urgent,
            published_by=actor,
            expires_at=expires_at,
            communication=communication,
            volunteer_activity=volunteer_activity,
            attachment=attachment,
        )
        record_event(
            "announcement.published",
            actor=actor,
            request=request,
            target=announcement,
            metadata={
                "audience": audience,
                "urgent": urgent,
                "expires": expires_at is not None,
                **({"attachment_id": attachment.pk} if attachment is not None else {}),
            },
        )
        if communication is None:
            from comms.tasks import email_announcement

            announcement_id = announcement.pk
            transaction.on_commit(lambda: email_announcement.defer(announcement_id=announcement_id))
    return announcement


def correct_announcement(
    announcement: Announcement, *, title: str, body: str, actor, attachment=None, request=None
) -> Announcement:
    """Post a correction: a new announcement for the same people, which the old one links to.
    ``attachment``: the PDF that goes with the correction (the form starts with the old one's).
    The old one keeps its words, is marked corrected and leaves the dashboards."""
    from comms.models import AnnouncementChange

    require(actor, "announcement.publish")
    if announcement.audience not in (Audience.MEMBERS, Audience.BOARD):
        raise CommsError("Only announcements to all owners or to the board can be corrected here.")
    if announcement.from_committee_id is not None:
        # Its replies go to the committee, which a new one from the board would lose.
        raise CommsError("The committee announces its own event again. You can take this one down.")
    with transaction.atomic():
        locked = Announcement.objects.select_for_update().get(pk=announcement.pk)
        if not Announcement.objects.uncorrected().filter(pk=locked.pk).exists():
            raise CommsError("This announcement already has a correction. Correct that one.")
        correction = publish_announcement(
            title=title,
            body=body,
            audience=locked.audience,
            urgent=locked.urgent,
            expires_at=locked.expires_at if not locked.expired() else None,
            volunteer_activity=locked.volunteer_activity,
            attachment=attachment,
            actor=actor,
            request=request,
        )
        AnnouncementChange.objects.create(announcement=locked, correction=correction, by=actor)
        record_event(
            "announcement.corrected",
            actor=actor,
            request=request,
            target=locked,
            metadata={"correction_id": correction.pk},
        )
    return correction


def _other_correction(announcement: Announcement) -> Announcement | None:
    """The correction owners read instead of this one: posted for the same announcement while
    this one was taken down (#785). None when this one has a correction of its own."""
    noted = Announcement.objects.all()._noted()
    if noted.get(pk=announcement.pk).corrected_by is not None:
        return None
    for pk in _corrects(announcement.pk):
        if (other := noted.standing_correction(noted.get(pk=pk).corrected_by)) is not None:
            return other
    return None


def _corrects(pk: int) -> list[int]:
    """The announcements this one corrects, nearest first: a correction can itself be one
    of a correction."""
    from comms.models import AnnouncementChange

    found: list[int] = []
    while pk := (
        AnnouncementChange.objects.filter(correction_id=pk)
        .values_list("announcement_id", flat=True)
        .first()
    ):
        found.append(pk)
    return found


def set_taken_down(announcement: Announcement, *, down: bool, actor, request=None) -> bool:
    """Take an announcement down, or put it back: owners stop or start seeing it, the board
    always does. Returns False when it already is that way."""
    from comms.models import AnnouncementChange

    require(actor, "announcement.publish")
    with transaction.atomic():
        # The ones it corrects too: a new correction of those is posted under their lock.
        chain = [announcement.pk, *_corrects(announcement.pk)]
        rows = Announcement.objects.select_for_update().filter(pk__in=chain).order_by("pk")
        locked = next(row for row in rows if row.pk == announcement.pk)
        last = (
            AnnouncementChange.objects.filter(announcement=locked, correction__isnull=True)
            .order_by("-at", "-id")
            .first()
        )
        if bool(last and last.taken_down) == down:
            return False
        if not down and (other := _other_correction(locked)) is not None:
            raise CommsError(
                f"Not put back: another correction, \u201c{other.title}\u201d, was posted in its "
                "place. Take that one down first."
            )
        AnnouncementChange.objects.create(announcement=locked, taken_down=down, by=actor)
        record_event(
            "announcement.taken_down" if down else "announcement.put_back",
            actor=actor,
            request=request,
            target=locked,
            metadata={"audience": locked.audience},
        )
    return True


def shown_again(announcement: Announcement) -> bool:
    """Whether taking this correction down brought an earlier announcement back to owners'
    dashboards: the one it corrected, or the first of a chain of corrections."""
    return Announcement.objects.current().filter(pk__in=_corrects(announcement.pk)).exists()


STATEMENT_KIND = "statement"  # comms CommunicationKind


def mail_paper_statements(*, year: int, month: int) -> int | None:
    """The monthly statements on paper (owner 2026-12-07: "mailed
    automatically each month through the same layer, from the same run
    that emails the statement homes"; routine, the amounts from the books,
    so no approval). This period's batch for the homes that get statements
    on paper (``comms.paper_statements``, at most one per period), and each
    former owner who still owes and gets paper (``ledger.former_owners``),
    recorded as one owner communication, released at once and queued on
    Paper mail with the usual reminders. Idempotent: a rerun makes nothing
    new. Returns the communication id, or None when nothing was mailed."""
    import datetime as _dt

    from comms import owner_comms, paper_statements
    from comms.models import DeliveryReason
    from core import locks
    from core.policy import SYSTEM

    on = _dt.date(year, month, 1)
    period = paper_statements.current(on)
    if period is None or not paper_statements.ready(period):
        return None
    key = period["key"]
    from ledger import former_owners

    with transaction.atomic():
        locks.lock("comms_mailing_statement_run", key)
        comm = owner_comms.latest(STATEMENT_KIND, None, key)
        if comm is None:
            # The batch staff already prepared for this period, else a new one.
            batch = paper_statements.batch_for(key)
            if batch is None and paper_statements.recipients(period):
                batch = paper_statements.prepare(actor=SYSTEM, on=on)
            comm = owner_comms.draft(
                kind=STATEMENT_KIND,
                source_key=key,
                subject=f"Statements for {period['label']}",
                body=batch.body if batch else paper_statements.body(),
                facts={
                    "period": period["label"],
                    "letters": batch.letters_count if batch else 0,
                },
                approval_required=False,
                actor=SYSTEM,
            )
            plan = []
            for g in batch.groups if batch else []:
                for person_id in g.get("people", []):
                    plan.append(
                        {
                            "person_id": person_id,
                            "lot_ids": [g["lot"]],
                            "emails": [],
                            "channel": "paper",
                            "reason": DeliveryReason.STATEMENT_PAPER,
                        }
                    )
            # The rule "one owner by email is enough" (owner 2026-12-07): the
            # owners it left out of the batch, recorded as such per home.
            for lot_id, people in paper_statements.covered(period):
                for person_id in people:
                    plan.append(
                        {
                            "person_id": person_id,
                            "lot_ids": [lot_id],
                            "emails": [],
                            "channel": "none",
                            "reason": DeliveryReason.ONE_OWNER,
                        }
                    )
            # ``paper=False``: without a batch there is no letter to send, and
            # a covering letter alone would promise a statement it lacks.
            owner_comms.release_routine(comm, mailing=batch, paper=False, plan=plan)
        # Former owners who still owe and chose paper: their own letters,
        # once a month each (ledger.former_owners keeps that record).
        # With those made just before for an email that failed, or by a run that
        # stopped before it recorded them.
        former_owners.mail_statements(year=year, month=month)
        for lot_id, people, mailing_id in former_owners.statement_letters(
            f"{year:04d}-{month:02d}"
        ):
            # Another month's run in the same calendar month recorded it already
            # (0.170.0 review SIR-504).
            if owner_comms.recorded_elsewhere(comm, mailing_id):
                continue
            owner_comms.add_delivery(
                comm,
                lot_id=lot_id,
                person_ids=people,
                mailing_id=mailing_id,
                reason=DeliveryReason.FORMER_OWNER,
            )
    return comm.pk


def _register_statements() -> None:
    from comms import owner_comms

    owner_comms.register(
        STATEMENT_KIND,
        owner_comms.Source(
            label="monthly statements",
            title=lambda comm: f"the paper statements for {comm.facts.get('period', '')}",
            url=lambda comm: reverse("paper_mail") + "#statements",
            emails=False,  # the statement run emails each account's statement itself
        ),
    )


ANNOUNCEMENT_KIND = "announcement"  # comms CommunicationKind


def _mailed_announcement_text(
    *, title: str, body: str, audience: str, prelaunch: bool, actor
) -> tuple[str, str]:
    """(subject, body) of an announcement that is also mailed, checked: the
    draft and its preview refuse the same things and carry the same words."""
    from comms import mailhold

    require(actor, "announcement.publish")
    if prelaunch and not mailhold.active():
        raise CommsError(
            "A pre-launch send is only for while the pre-launch message hold is on; "
            "send it as a usual announcement."
        )
    if audience != Audience.MEMBERS:
        raise CommsError("Only an announcement to members is mailed.")
    if not single_line(title) or not body.strip():
        raise CommsError("An announcement needs a title and a message.")
    return single_line(title)[:200], body.strip()


def preview_mailed_announcement(
    *,
    title: str,
    body: str,
    audience: str = Audience.MEMBERS,
    expires_at=None,
    prelaunch: bool = False,
    attachment=None,
    actor,
) -> bytes:
    """The PDF of the letters :func:`draft_mailed_announcement` would mail
    once approved, to read before submitting (owner 2026-12-22). Nothing is
    drafted, published, sent or recorded."""
    from comms import owner_comms

    subject, body = _mailed_announcement_text(
        title=title, body=body, audience=audience, prelaunch=prelaunch, actor=actor
    )
    _expiry(expires_at)  # refused here too, not first on Publish
    try:
        return owner_comms.preview_letters(
            actor=actor, subject=subject, body=body, prelaunch=prelaunch, attachment=attachment
        )
    except owner_comms.CommunicationError as exc:
        raise CommsError(str(exc)) from exc


def draft_mailed_announcement(
    *,
    title: str,
    body: str,
    audience: str = Audience.MEMBERS,
    urgent: bool = False,
    expires_at=None,
    prelaunch: bool = False,
    attachment=None,
    actor,
    request=None,
):
    """An announcement that is also mailed to the homes that get paper (owner
    2026-12-07): an owner notice. Nothing is published until a board member
    other than the writer approves it; then it is published on the portal
    and each home gets the same title and text by its chosen method (owner
    2026-12-07): the full text by email, with a link to its page, or a
    paper letter (``comms.owner_comms``). Its page offers the letter as a
    PDF. ``attachment``: a PDF that goes with the email and behind the letter
    (D-MAIL-ATTACH).

    ``prelaunch`` (D-PRELAUNCH, owner 2026-12-18): only while the pre-launch
    message hold is on; a board member, the writer too (D-ASK), sends it with
    a fresh check, and it then goes past the hold by email to every
    owner with an address on file and on paper to the rest."""
    from comms import owner_comms

    subject, body = _mailed_announcement_text(
        title=title, body=body, audience=audience, prelaunch=prelaunch, actor=actor
    )
    expires = _expiry(expires_at)
    try:
        return owner_comms.draft(
            kind=ANNOUNCEMENT_KIND,
            subject=subject,
            body=body,
            options={
                "urgent": bool(urgent),
                "expires_at": expires.isoformat() if expires else "",
                **({"prelaunch": True} if prelaunch else {}),
                **({"attachment": attachment.pk} if attachment is not None else {}),
            },
            actor=actor,
            request=request,
            source_key=f"draft-{timezone.now().timestamp():.6f}",
        )
    except owner_comms.CommunicationError as exc:
        raise CommsError(str(exc)) from exc


def _announcement_on_release(comm, release, actor, request) -> None:
    """Approved: publish it as written (the same title and text as the
    letters and the emails), linked to the communication."""
    import datetime as _dt

    from comms import owner_comms

    options = comm.options or {}
    expires = options.get("expires_at") or None
    if expires:
        expires = _dt.datetime.fromisoformat(expires)
        if expires <= timezone.now():
            expires = None
    publish_announcement(
        title=comm.subject,
        body=comm.body,
        audience=Audience.MEMBERS,
        urgent=bool(options.get("urgent")),
        expires_at=expires,
        actor=actor,
        request=request,
        communication=comm,
        attachment=owner_comms.attachment_of(comm),
    )


def _announcement_link(comm) -> str:
    from django.conf import settings

    from core.scoping import system_access

    with system_access("announcement link"):
        pk = Announcement.objects.filter(communication=comm).values_list("pk", flat=True).first()
    if pk is None:
        return ""
    return settings.PORTAL_BASE_URL + reverse("announcement_detail", args=[pk])


def mail_attachment_shown(user, attachment_id: int) -> bool:
    """Whether ``user`` reads something in this app that this PDF goes with (D-MAIL-ATTACH):
    an announcement of theirs, or, for who prepares mailings, a notice or a mailing."""
    from comms.models import Mailing, OwnerCommunication
    from core import policy

    if policy.can(user, "announcement.view") and (
        Announcement.objects.for_user(user).filter(attachment_id=attachment_id).exists()
    ):
        return True
    if (
        policy.can(user, "owner_comms.view")
        and OwnerCommunication.objects.for_user(user)
        .filter(options__attachment=attachment_id)
        .exists()
    ):
        return True
    return (
        policy.can(user, "mail.print")
        and Mailing.objects.for_user(user).filter(shared_values__attachment=attachment_id).exists()
    )


def register_announcements() -> None:
    from comms import owner_comms

    _register_statements()
    owner_comms.register(
        ANNOUNCEMENT_KIND,
        owner_comms.Source(
            label="announcement by mail",
            title=lambda comm: f"the announcement “{comm.subject}” by mail",
            url=lambda comm: reverse("announcements"),
            on_release=_announcement_on_release,
            # Owner 2026-12-07: the email homes get the full text by email
            # (the letter's words) with a link to its page.
            email_link=_announcement_link,
        ),
    )


def _expiry(value):
    """A date (the end of that day, community time) or an aware datetime,
    after now; None for no expiry."""
    import datetime

    from django.utils import timezone

    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        at = value if timezone.is_aware(value) else timezone.make_aware(value)
    elif isinstance(value, datetime.date):
        at = timezone.make_aware(datetime.datetime.combine(value, datetime.time(23, 59, 59)))
    else:
        raise CommsError("Choose a date for the expiry.")
    if at <= timezone.now():
        raise CommsError("The expiry must be after it is published.")
    return at


# --- The dashboard's Latest news (owner, 2026-12-02) ---------------------------------------

DASHBOARD_NEWS = 2


def hidden_ids(user) -> set[int]:
    """Announcements this login hid from its own dashboard (the newest row
    of each pair decides)."""
    from comms.models import AnnouncementDismissal

    state: dict[int, bool] = {}
    for announcement_id, hidden in AnnouncementDismissal.objects.filter(user=user).values_list(
        "announcement_id", "hidden"
    ):
        state[announcement_id] = hidden
    return {pk for pk, hidden in state.items() if hidden}


def dashboard_news(user, *, limit: int = DASHBOARD_NEWS, members_only: bool = False) -> list:
    """The dashboard's Latest news: announcements in this person's audience
    (``Announcement.objects.for_user``), not expired and not hidden by this
    login, urgent first then newest, as ``(announcement, read)``."""
    from django.db.models import Q
    from django.utils import timezone

    from comms.models import Audience

    news = (
        Announcement.objects.for_user(user)
        .current()
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    )
    if members_only:
        news = news.filter(audience=Audience.MEMBERS)
    hidden = hidden_ids(user)
    if hidden:
        news = news.exclude(pk__in=hidden)
    rows = list(news.order_by("-urgent", "-published_at", "-id")[:limit])
    read = set(
        AnnouncementRead.objects.filter(
            user=user, announcement_id__in=[a.pk for a in rows]
        ).values_list("announcement_id", flat=True)
    )
    return [(a, a.pk in read) for a in rows]


def set_dashboard_hidden(announcement: Announcement, user, *, hidden: bool) -> None:
    """Hide an announcement from this login's own dashboard, or show it
    again: a new append-only row, never a change; the caller fetched the
    announcement through ``for_user`` (out of audience is 404). Per-login
    display preferences are not audited (as the Board/Owner notice)."""
    from comms.models import AnnouncementDismissal
    from core import preview

    if preview.current_for(user) is not None:
        return  # a preview changes nothing
    if (announcement.pk in hidden_ids(user)) == hidden:
        return
    AnnouncementDismissal.objects.create(announcement=announcement, user=user, hidden=hidden)


def mark_read(announcement: Announcement, user) -> None:
    from core import preview

    if preview.current_for(user) is not None:
        return  # a preview marks nothing read (read-only)
    try:
        with transaction.atomic():
            AnnouncementRead.objects.create(announcement=announcement, user=user)
    except IntegrityError:
        pass


def recipients_for(audience: str) -> list[str]:
    """Emails of active logins who can see this audience."""
    from accounts.models import User
    from community.services import notice_emails_for_users
    from core import policy

    action = "announcement.view" if audience == Audience.MEMBERS else "document.view_board"
    users = [u for u in User.objects.filter(is_active=True) if policy.can(u, action)]
    out = [u.email for u in users]
    if audience == Audience.MEMBERS:
        # Extra addresses people asked to get notices at (their own choice).
        out += notice_emails_for_users(users)
    # One email per address, however many people share it (#689).
    return list({e.strip().lower(): e for e in reversed(out)}.values())[::-1]


def owners_by_email_without_sign_in() -> list[str]:
    """Emails of current owners who chose email and have no working sign-in
    (a login is optional, D-NOLOGIN), with the extra addresses they gave for
    notices: an announcement's link would show them nothing."""
    from community.models import ContactProfile, Ownership, Person
    from community.services import email_on_file, notice_emails
    from core.scoping import system_access
    from payments.pay_codes import signed_up

    with system_access("announcement: owners without a sign-in"):
        people = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().values("person_id"),
            )
            .filter(
                pk__in=ContactProfile.objects.filter(electronic_notice_consent=True).values(
                    "person_id"
                )
            )
            .select_related("user")
            .order_by("pk")
        )
        signs_in = signed_up([p.user_id for p in people if p.user_id and p.user.is_active])
        out: dict[str, str] = {}
        for person in people:
            address = email_on_file(person)  # none while their login is switched off
            if not address or person.user_id in signs_in:
                continue
            for each in [address, *notice_emails(person)]:
                out.setdefault(each.strip().lower(), each)
    return list(out.values())


def create_event(
    *,
    title: str,
    starts_at,
    ends_at=None,
    location: str = "",
    join_url: str = "",
    description: str = "",
    audience: str = Audience.MEMBERS,
    committee=None,
    acorn_look: str = "",
    actor,
    request=None,
) -> Event:
    """Board/manager events; a committee's own event may also be created by
    that committee's members (checked through governance.services)."""
    if committee is not None:
        from governance.services import require_committee_member

        require_committee_member(actor, committee)
        audience = Audience.COMMITTEE
    else:
        require(actor, "calendar.manage")
        if audience not in (Audience.MEMBERS, Audience.BOARD):
            raise CommsError("Unknown audience.")
    if not single_line(title):
        raise CommsError("An event needs a title.")
    description = (description or "").strip()[:4000]
    if ends_at and ends_at < starts_at:
        raise CommsError("An event cannot end before it starts.")
    from django.core.exceptions import ValidationError

    from comms.calendar_links import clean_join_url

    try:
        join_url = clean_join_url(join_url)
    except ValidationError as exc:
        raise CommsError(" ".join(exc.messages)) from exc
    from community.acorn_looks import EVENT_LOOKS

    if acorn_look and (acorn_look not in EVENT_LOOKS or audience != Audience.MEMBERS):
        raise CommsError("Acorn's look is only for events for the whole community.")
    event = Event.objects.create(
        title=single_line(title)[:200],
        starts_at=starts_at,
        ends_at=ends_at,
        location=location.strip()[:200],
        join_url=join_url,
        description=description,
        audience=audience,
        committee=committee,
        acorn_look=acorn_look or "",
        created_by=actor,
    )
    record_event(
        "event.created",
        actor=actor,
        request=request,
        target=event,
        metadata={"audience": audience, "acorn_look": acorn_look or ""},
    )
    return event


COMMITTEE_EVENT_FIELDS = ("title", "starts_at", "ends_at", "location", "join_url", "description")


def update_committee_event(event: Event, *, actor, request=None, **fields) -> Event:
    """Change every detail of a committee's own event (owner 2026-12-04): any
    active member of that committee, until the event has started. Audited
    with the names of the fields changed."""
    from django.core.exceptions import PermissionDenied, ValidationError

    from comms.calendar_links import clean_join_url
    from governance.services import require_committee_member

    unknown = set(fields) - set(COMMITTEE_EVENT_FIELDS)
    if unknown:
        raise CommsError("Unknown field.")
    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event.pk)
        if event.committee_id is None or event.audience != Audience.COMMITTEE:
            raise PermissionDenied("event")
        if event.hosted_by_id is not None:
            raise PermissionDenied("event")  # a Social event: comms.social.update_event
        require_committee_member(actor, event.committee)
        from comms.social import _refuse_read_only

        _refuse_read_only(actor)
        if event.cancelled:
            raise CommsError("This event was canceled.")
        if event.starts_at <= timezone.now():
            raise CommsError("This event has started; it can no longer be changed.")
        clean, was = {}, (event.starts_at, event.location)
        for name, value in fields.items():
            if name == "title":
                value = single_line(value)[:200]
                if not value:
                    raise CommsError("An event needs a title.")
            elif name == "location":
                value = single_line(value or "")[:200]
            elif name == "description":
                value = (value or "").strip()[:4000]
            elif name == "join_url":
                try:
                    value = clean_join_url(value or "")
                except ValidationError as exc:
                    raise CommsError(" ".join(exc.messages)) from exc
            clean[name] = value
        changed = []
        for name, value in clean.items():
            if getattr(event, name) != value:
                setattr(event, name, value)
                changed.append(name)
        if event.ends_at and event.ends_at < event.starts_at:
            raise CommsError("An event cannot end before it starts.")
        if changed:
            event.save(update_fields=changed)
            record_event(
                "event.changed",
                actor=actor,
                request=request,
                target=event,
                metadata={"fields": " ".join(sorted(changed)), "committee_id": event.committee_id},
            )
            from comms.rsvp import tell_going_changed

            tell_going_changed(event, changed, was)
    return event


def cancel_event(event: Event, *, actor, request=None) -> Event:
    require(actor, "calendar.manage")
    from comms.rsvp import tell_going_canceled

    with transaction.atomic():
        # On the locked row: a second press never emails everyone again.
        locked = Event.objects.select_for_update()
        if event.cancelled or locked.get(pk=event.pk).cancelled:
            raise CommsError("Already canceled.")
        event.refresh_from_db()  # the emails name the day it has now
        event.cancelled = True
        event.save(update_fields=["cancelled"])
        record_event("event.cancelled", actor=actor, request=request, target=event)
        tell_going_canceled(event)
    from operations.volunteer_shifts import event_canceled

    event_canceled(event)  # the runners of its volunteer shifts are told (D-VOLUNTEER-KINDS)
    return event


def with_page_urls(events, user) -> list[Event]:
    """Give each event its page as ``page_url``: the event page, or the
    meeting page for an event a meeting made when this person may open that
    meeting (D49: clicking an event opens its page)."""
    from django.urls import reverse

    from governance.services import meetings_for_events

    events = list(events)
    meetings = meetings_for_events([e.pk for e in events], user)
    for e in events:
        m = meetings.get(e.pk)
        e.page_url = (
            reverse("meeting_detail", args=[m.pk]) if m else reverse("event_detail", args=[e.pk])
        )
    return events


def upcoming(user):
    return (
        Event.objects.for_user(user)
        .filter(starts_at__gte=timezone.now() - timezone.timedelta(hours=6))
        .select_related("committee", "hosted_by")
    )


# --- FAQ ----------------------------------------------------------------------------


def save_faq(
    *,
    question: str,
    answer: str,
    category: str = "",
    sort_order: int = 100,
    published: bool = True,
    entry=None,
    actor,
    request=None,
):
    from comms.models import FaqEntry

    require(actor, "faq.manage")
    question = single_line(question)[:300]
    answer = (answer or "").strip()[:10_000]
    if not question or not answer:
        raise CommsError("A question and an answer are needed.")
    fields = {
        "question": question,
        "answer": answer,
        "category": single_line(category)[:80],
        "sort_order": max(0, min(int(sort_order or 100), 999)),
        "published": bool(published),
        "updated_by": actor,
        "updated_at": timezone.now(),
    }
    if entry is None:
        entry = FaqEntry.objects.create(**fields)
    else:
        FaqEntry.objects.filter(pk=entry.pk).update(**fields)
        entry.refresh_from_db()
    record_event(
        "faq.saved",
        actor=actor,
        request=request,
        target=entry,
        metadata={"published": entry.published},
    )
    return entry


# --- Paper mail (D55): what other apps may ask -----------------------------------------


def paper_notice_status(meeting, user) -> dict:
    """For the meeting page: how many homes need a paper notice and whether
    a paper notice mailing was prepared or mailed. Empty unless ``user`` may
    print paper mail (board and manager), and for executive sessions."""
    from core.policy import can

    if not can(user, "mail.print") or meeting.kind == "executive":
        return {}
    from comms import papermail

    groups = papermail.who_gets_paper()
    return {
        "can_print_mail": True,
        "paper_homes": len({g["lot"].pk for g in groups}),
        # 0.89.0 (walkthrough P5): Paper mail prepares a meeting notice by
        # hand only for a notice sent before 0.83.0; for any other meeting
        # the link only bounced back to Paper mail, so it is not offered.
        "by_hand": bool(papermail.legacy_meetings([meeting])),
        **papermail.meeting_status(meeting),
    }


def case_copy_state(letter) -> str:
    """Whether this case letter has a paper copy already ("" when not)."""
    from comms import papermail

    return papermail.case_copy_state(letter)


def paper_copy_of_case_letter(letter, *, actor, request=None, again: bool = True):
    """Collections hook (WT-006): prepare a one-home paper mailing from a
    collection case's letter; returns the mailing. Raises ValueError
    (PaperMailError) when it cannot be prepared."""
    from comms import papermail
    from comms.papermail import PaperMailError
    from core import conflicts
    from core.scoping import system_access

    with system_access("own matter: case of the letter"):
        case = letter.case
    # Own matters (D65): a letter about one's own home's arrears.
    conflicts.refuse(
        actor,
        case,
        area="collection",
        action="paper_copy",
        request=request,
        error=PaperMailError,
    )
    return papermail.prepare_case_copy(letter, actor=actor, request=request, again=again)


def paper_homes_count(user) -> int | None:
    """Homes that get paper now, for hooks on other pages (None when
    ``user`` may not print paper mail)."""
    from core.policy import can

    if not can(user, "mail.print"):
        return None
    from comms import papermail

    return len({g["lot"].pk for g in papermail.who_gets_paper()})


def register_communication_source(kind: str, source) -> None:
    """A kind of owner communication (owner 2026-12-07, ``comms.owner_comms``):
    ``source`` is a ``comms.owner_comms.Source``."""
    from comms import owner_comms

    owner_comms.register(kind, source)


def communication_source(**kwargs):
    """Build a ``comms.owner_comms.Source`` (for apps that register one)."""
    from comms import owner_comms

    return owner_comms.Source(**kwargs)


def draft_owner_communication(**kwargs):
    """Draft an owner communication for the board's approval
    (``comms.owner_comms.draft``)."""
    from comms import owner_comms

    return owner_comms.draft(**kwargs)


def release_owner_communication(communication, **kwargs):
    """Send a routine communication that needs no approval
    (``comms.owner_comms.release_routine``)."""
    from comms import owner_comms

    return owner_comms.release_routine(communication, **kwargs)


def latest_owner_communication(kind: str, source_id: int | None = None, source_key: str = ""):
    from comms import owner_comms

    return owner_comms.latest(kind, source_id, source_key)


def owner_communication_status(kind: str, source_id: int | None = None, source_key: str = ""):
    """For a source's own page: its latest communication, the state in
    words and its page, or None."""
    from comms import owner_comms

    return owner_comms.source_status(kind, source_id, source_key)


def owner_communication_given(kind: str, source_id: int | None = None, source_key: str = ""):
    """Every released communication of a source and when everyone it goes to had
    been given it, its letters mailed included (``comms.owner_comms.given``)."""
    from comms import owner_comms

    return owner_comms.given(kind, source_id, source_key)


def owner_communication_error():
    from comms import owner_comms

    return owner_comms.CommunicationError


def prepare_opening_statements(groups, *, opening_on, actor, request=None):
    """The go-live opening statements on paper (D169): one statement
    batch on Paper mail (``comms.paper_statements.prepare_opening``)."""
    from comms import paper_statements

    return paper_statements.prepare_opening(
        groups, opening_on=opening_on, actor=actor, request=request
    )


def prepare_home_statement(
    groups,
    *,
    subject: str,
    body: str,
    lot_id: int,
    enclosure: dict,
    actor,
    request=None,
    certified: bool = False,
    receipt: bool | None = None,
):
    """One home's statement by post (owner 2026-12-02, ledger/statement_send.py):
    a Paper mail letter per postal address with the statement enclosed
    (``enclosure`` ids only, made again whenever it prints). Raises
    ``papermail.PaperMailError``."""
    from comms import papermail

    return papermail.create_mailing(
        actor=actor,
        defaults=papermail.source_defaults(),
        subject=subject,
        body=body,
        lot_id=lot_id,
        groups=list(groups),
        request=request,
        enclosure=enclosure,
        certified=certified,
        receipt=receipt,
    )


def print_mail_outlook(letters: int, pages: int) -> dict:
    """Before a mailing exists (one home's statement, ledger/statement_send.py):
    whether the chosen print-and-mail service would send ``letters`` letters
    of ``pages`` pages each with an enclosure (``ready``; else ``problem``
    when a service is chosen but cannot), its name, whether it is in test
    mode (nothing mailed), and the estimated cost from the board's price
    rules (``cost_cents``; the services' orders carry no price)."""
    from comms import print_mail
    from comms.models import ProviderPiece

    chosen = print_mail.feature_on() and print_mail.provider() != print_mail.SELF
    ready, why = print_mail.service_ready(enclosure=True)
    out = {
        "ready": ready,
        "chosen": chosen,
        "name": print_mail.provider_name() if chosen else "",
        "problem": why if chosen and not ready else "",
        "test_mode": False,
        "cost_cents": 0,
        # How it goes, for the question before it does (D-ASK).
        "how": "On paper, waiting in Paper mail to print",
        "prices": {},  # cents by mail class; empty when nothing is charged
    }
    if ready:
        out["test_mode"] = bool(print_mail.test_mode())
        out["cost_cents"] = print_mail.price_of(
            letters,
            max(pages, 1),
            ProviderPiece.REGULAR,
            receipt=False,
            address_page=print_mail.adds_page(),
        )
        if out["test_mode"]:
            out["how"] = f"Through {out['name']} in test mode: nothing is mailed"
            return out
        out["how"] = f"By printed mail through {out['name']}"
        for name in ("first_class", "certified", "certified_receipt"):
            # A certified letter goes with a First-Class copy.
            certified = name != "first_class" and print_mail.price_of(
                letters,
                max(pages, 1),
                ProviderPiece.CERTIFIED,
                receipt=name == "certified_receipt",
                address_page=print_mail.adds_page(),
            )
            out["prices"][name] = out["cost_cents"] + (certified or 0)
    return out


def mailing_outcome(mailing_id: int) -> dict:
    """Where a prepared mailing stands, for a log line: ``state`` "service"
    (sent through a print-and-mail service), "service_test" (its test mode:
    nothing mailed), "mailed" (marked mailed by hand), "not_sent" or
    "waiting" (in Paper mail to print), with the service's name and the date."""
    from comms import print_mail
    from comms.models import MailingEvent, ProviderMailing
    from core.scoping import system_access

    with system_access("mailing outcome"):
        sent = ProviderMailing.objects.filter(mailing_id=mailing_id).first()
        event = MailingEvent.objects.filter(mailing_id=mailing_id).first()
    if sent is not None:
        name = print_mail.PROVIDER_NAMES.get(sent.provider, sent.provider)
        return {
            "state": "service" if sent.live else "service_test",
            "name": name,
            "on": timezone.localdate(sent.sent_at),
        }
    if event is not None and event.kind == "mailed":
        return {"state": "mailed", "name": "", "on": event.mailed_on}
    if event is not None:
        return {"state": "not_sent", "name": "", "on": timezone.localdate(event.recorded_at)}
    return {"state": "waiting", "name": "", "on": None}


def paper_statements_for_lot(lot_id: int) -> list[dict]:
    """Paper statement batches that included this home (0.55), for the
    board's home account page; the caller checked access to that home."""
    from comms import paper_statements

    return paper_statements.for_lot(lot_id)


def case_letter_sent_by_service(letter) -> bool:
    """Collections hook (D155): was a paper copy of this case letter sent
    through the print-and-mail service (its cost is then charged from there)?"""
    from comms.models import CaseLetterCopy, ProviderMailing
    from core.scoping import system_access

    with system_access("case letter copies"):
        mailings = CaseLetterCopy.objects.filter(letter=letter).values("mailing_id")
        return ProviderMailing.objects.filter(mailing_id__in=mailings).exists()


def address_window() -> dict:
    """Where a mailed letter puts the recipient (and, with a double-window
    envelope, the return address), in points from the page's left and top
    edges, from Paper mail's settings (the house style, 0.58.0)."""
    from comms.models import WindowStyle
    from comms.papermail import settings as paper_settings

    conf = paper_settings()
    inch = 72
    return {
        "left": float(conf.address_left_in) * inch,
        "top": float(conf.address_top_in) * inch,
        "double": conf.window == WindowStyle.DOUBLE,
        "return_left": float(conf.return_left_in) * inch,
        "return_top": float(conf.return_top_in) * inch,
    }


def send_if_service_ready(
    mailing_id: int,
    *,
    actor,
    request=None,
    receipt: bool | None = None,
    background: bool = False,
) -> tuple[str, dict]:
    """(outcome, {"provider", "name", "problem"}) for a prepared Paper mail
    mailing (owner 2026-12-02): sent at once through the chosen print-and-mail
    service when it is ready (``print_mail.service_ready``: the Paper mail
    page's own checks, a live key refused on the test system; a mailing with
    an enclosure needs a service that prints PDFs), through ``print_mail.send``
    (First-Class unless the wording is certified, the postage expense line,
    recorded like any service send). Outcomes: "paper" (it waits in Paper
    mail to print; ``problem`` says why when a service is chosen),
    "service", "service_queued" (DocuPost), "service_test" (test key: mails
    nothing) or "service_failed" (the mailing stays open, not sent);
    ``skipped`` counts letters the service could not take (the rest went). Never
    raises: the caller's own record stands whatever the service does.
    ``receipt``: a certified copy with a return receipt (default: what the
    mailing was prepared with, ``papermail.receipt_wanted``). ``background``
    (owner 2026-12-04, Send by paper mail): the refusals come now, the letters go
    from the background worker (``comms.service_send``) and the outcome is
    "service_sending" with ``send_id``; the mailing's page follows it."""
    import logging

    from comms import papermail, print_mail, service_send
    from comms.models import Mailing
    from core.scoping import system_access

    with system_access("send a prepared mailing through the service"):
        mailing = Mailing.objects.get(pk=mailing_id)
    chosen = print_mail.feature_on() and print_mail.provider() != print_mail.SELF
    ready, why = print_mail.service_ready(enclosure=papermail.carries_enclosure(mailing))
    info = {"provider": "", "name": print_mail.provider_name() if chosen else ""}
    info["problem"] = why if chosen else ""
    if not ready:
        return "paper", info
    which = print_mail.provider()
    info.update(provider=which, problem="")
    try:
        quoted = None
        if which == print_mail.DOCUPOST:
            quoted = print_mail.quote(mailing).total_cents
        if background:
            send, _created = service_send.queue(
                mailing,
                actor=actor,
                category=print_mail.default_category(print_mail.mail_type(mailing)),
                receipt=papermail.receipt_wanted(mailing) if receipt is None else bool(receipt),
                quoted_cents=quoted,
                request=request,
            )
            info["send_id"] = send.pk
            return "service_sending", info
        result = service_send.send_through(
            mailing,
            actor=actor,
            category=print_mail.default_category(print_mail.mail_type(mailing)),
            receipt=papermail.receipt_wanted(mailing) if receipt is None else bool(receipt),
            quoted_cents=quoted,
            request=request,
        )
    except print_mail.PrintMailError as exc:
        info["problem"] = str(exc)
        return "service_failed", info
    except Exception as exc:  # the service's trouble never undoes the caller's record
        logging.getLogger(__name__).warning(
            "comms.service_send_failed", extra={"exc_type": type(exc).__name__}
        )
        info["problem"] = "the service could not be reached"
        return "service_failed", info
    # Letters the service could not take went no further (owner 2026-12-04):
    # the caller says so; they print from the mailing's page.
    info["skipped"] = result["skipped"]
    if result["live"] is None:
        return "service_queued", info
    return ("service" if result["live"] else "service_test"), info


def paper_fee_entry_ids(end=None) -> set[int]:
    """The ledger entries that are paper statement fees (D-PAPERFEE), posted
    on or before ``end``: the books give them their own income account
    (Accounting setup ``paper_fee``, 4920 from 0.129.0), found through
    ``PaperMailFee.entry``."""
    from comms.models import PaperMailFee
    from ledger import services as ledger

    rows = PaperMailFee.objects.unscoped("paper statement fees")
    ids = ledger.with_moved_copies(rows.values_list("entry_id", flat=True))
    if end is None or not ids:
        return ids
    return ledger.entry_ids_posted_by(ids, end)
