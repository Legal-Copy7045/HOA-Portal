"""Replies to several people on a thread (0.73.0, D-MULTI-REPLY, owner
2026-12-04).

The owner's words: "If there are people's email addresses on the thread that
aren't members of the portal, then email should just be email - if they're
all portal members, direct them to the portal." Outside addresses get
"Their own reply code".

* A board member or the manager on the board side of a request, ARC
  request, notice or work order (``thread.recipients``; never their own
  matter) addresses a reply to more people: people already on the thread,
  other People, and typed outside addresses (validated; the reply box warns
  that the text goes by plain email).
* A portal member (a person with an active login) is added as a
  ``ThreadParticipant``: they get the usual notice pointing to the portal,
  never the text, and read and answer the thread's public messages on the
  conversation page (``thread_conversation``) when the item itself is not
  theirs to open. Internal notes never reach them.
* Anyone else (a typed address, or a person in People without a login) gets
  a ``ThreadOutsideCode``: their own reply code, valid only for mail from
  that address and only for this thread, revocable, lapsing
  ``OUTSIDE_CODE_DAYS`` after the last email sent to it. Each public
  message on the thread then reaches them as a plain email carrying its
  text and a short quote of the message before it. Their emailed replies
  land on the thread marked "from outside", after the same sender check as
  any reply (``comms.inbox_match``; holds unchanged).
* Every email goes to one recipient: never a shared To or Cc list, so no
  address is shown to anyone else. Each one sent is an append-only
  ``ThreadDelivery`` row. Portal members on a thread with outside people
  keep the portal notice (the 0.60.0 rule holds for them).
* Names: ``writer_label`` is the one place that decides how a writer is
  named to the owner side and in outside emails; Anonymous mode
  (``comms.thread_anonymity``) turns other homeowners into "Another
  Homeowner" there. Audit and logs carry ids, counts and keyed hashes only.
"""

from __future__ import annotations

import datetime
import logging
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    InboxReplyCode,
    ThreadDelivery,
    ThreadDeliveryHow,
    ThreadOutsideCode,
    ThreadOutsideCodeRevoke,
    ThreadParticipant,
    ThreadParticipantEnd,
)
from core import policy
from core.scoping import system_access
from core.site_name import short_name

logger = logging.getLogger(__name__)

RECIPIENT_KINDS = ("request", "arc", "violation", "work_order")
MAX_PEOPLE = 20  # people added in one reply
MAX_OUTSIDE = 10  # outside addresses added in one reply
MAX_OUTSIDE_TEXT = 2000
OUTSIDE_CODE_DAYS = 180  # an outside code lapses this long after the last email to it
QUOTE_CHARS = 300
OUTSIDE_LABEL = "Someone outside the portal"


def _error(text: str):
    from comms.threads import ThreadError

    return ThreadError(text)


# --- Who is on a thread ----------------------------------------------------------------------


def participants(kind: str, subject_id: int) -> list[ThreadParticipant]:
    """The portal members the board added and has not taken off."""
    with system_access("thread participants"):
        return list(
            ThreadParticipant.objects.filter(
                subject_kind=kind, subject_id=subject_id, ended__isnull=True
            ).select_related("person__user")
        )


def is_participant(kind: str, subject_id: int, user) -> bool:
    person_id = getattr(policy.roles_for(user), "person_id", None) if user else None
    if not person_id or kind not in RECIPIENT_KINDS:
        return False
    with system_access("thread participant check"):
        return ThreadParticipant.objects.filter(
            subject_kind=kind, subject_id=subject_id, person_id=person_id, ended__isnull=True
        ).exists()


def _last_sent(code: ThreadOutsideCode):
    with system_access("outside code last email"):
        last = ThreadDelivery.objects.filter(outside_code=code).aggregate(m=Max("sent_at"))["m"]
    return max(last, code.issued_at) if last else code.issued_at


def code_valid(code: ThreadOutsideCode | None, now=None) -> bool:
    """Not revoked, and an email went to it within ``OUTSIDE_CODE_DAYS``."""
    if code is None:
        return False
    with system_access("outside code revoked"):
        if ThreadOutsideCodeRevoke.objects.filter(outside_code=code).exists():
            return False
    now = now or timezone.now()
    return now - _last_sent(code) <= datetime.timedelta(days=OUTSIDE_CODE_DAYS)


def outside_codes(kind: str, subject_id: int, now=None) -> list[ThreadOutsideCode]:
    """The outside addresses still on the thread (valid codes)."""
    with system_access("thread outside codes"):
        rows = list(
            ThreadOutsideCode.objects.filter(
                subject_kind=kind, subject_id=subject_id, revoked__isnull=True
            ).select_related("person")
        )
    return [c for c in rows if code_valid(c, now)]


def outside_code_record(code: str) -> ThreadOutsideCode | None:
    if not code:
        return None
    with system_access("outside code lookup"):
        return ThreadOutsideCode.objects.filter(code=code).select_related("person").first()


def outside_reply_address(code: ThreadOutsideCode) -> str:
    from comms import inbox

    local, at, domain = inbox.configured_reply_address().partition("@")
    if not (local and at and domain):
        return ""
    return f"{local}+{code.code}@{domain}"


def outside_enabled() -> bool:
    """Outside addresses need the association inbox (their replies come back
    to its reply address)."""
    from comms import inbox

    return inbox.feature_on() and bool(inbox.configured_reply_address())


# --- How a writer is named outside the board side --------------------------------------------


def _person_name(person) -> str:
    return (getattr(person, "display_name", "") or "").strip()


def writer_label(message, *, viewer=None, viewer_code=None, rows=None) -> str:
    """How the writer of ``message`` is named to the owner side (``viewer``,
    a login) or in an outside email (``viewer_code``, the recipient's
    code). The board voice for board messages; "You" for one's own;
    "Another Homeowner" for other homeowners while Anonymous mode hides
    them (``rows``: ``comms.thread_anonymity.rows_for``); an outside writer
    by the name the board gave them, never their address."""
    from comms import thread_anonymity, threads
    from core.people import display_name

    if threads.is_board_message(message):
        return threads.board_voice()
    rows = rows or thread_anonymity.rows_for(message.subject_kind, message.subject_id)
    hidden = rows.hides(message)
    if message.outside_code_id:
        if viewer_code is not None and message.outside_code_id == viewer_code.pk:
            return "You"
        code = message.outside_code
        if code.person_id:  # a person in People without a login: a homeowner side writer
            if hidden:
                return thread_anonymity.ANON_LABEL
            return _person_name(code.person) or OUTSIDE_LABEL
        return OUTSIDE_LABEL if hidden else (code.name or OUTSIDE_LABEL)
    if viewer is not None and message.author_id == getattr(viewer, "pk", None):
        return "You"
    if hidden:
        return thread_anonymity.ANON_LABEL
    return display_name(message.author) or "A homeowner"


def board_side_outside_label(code: ThreadOutsideCode) -> str:
    who = code.name or (_person_name(code.person) if code.person_id else "")
    return f"{who} ({code.address})" if who else code.address


# --- Adding people to a reply ----------------------------------------------------------------


def may_manage(kind: str, obj, user) -> bool:
    """The board side of this thread with ``thread.recipients`` (never one's
    own matter or a recused reviewer)."""
    from comms import threads

    if kind not in RECIPIENT_KINDS or not policy.can(user, "thread.recipients"):
        return False
    return threads.access(kind, obj, user).post_internal


_SPLIT = re.compile(r"[\s,;]+")


def parse_outside(text: str) -> list[str]:
    """Typed outside addresses: separated by commas, semicolons, spaces or
    lines; each a valid address of at most 254 characters, never the
    association's own reply domain; lower case, no repeats."""
    from comms import inbox

    text = (text or "").strip()
    if not text:
        return []
    if len(text) > MAX_OUTSIDE_TEXT:
        raise _error("That is too many addresses for one reply.")
    own_domain = inbox.configured_reply_address().rpartition("@")[2]
    out: list[str] = []
    for raw in _SPLIT.split(text):
        raw = raw.strip().strip("<>")
        if not raw:
            continue
        address = inbox.normalize_address(raw)
        if len(address) > 254:
            raise _error("One of the addresses is too long.")
        try:
            validate_email(address)
        except ValidationError:
            raise _error(
                "One of the outside addresses is not a valid email address. Check it and send "
                "again."
            ) from None
        if own_domain and address.rpartition("@")[2] == own_domain:
            raise _error("The association's own addresses cannot be added.")
        if address not in out:
            out.append(address)
    if len(out) > MAX_OUTSIDE:
        raise _error(f"Add at most {MAX_OUTSIDE} outside addresses in one reply.")
    return out


@dataclass
class Plan:
    """Who a reply goes to, resolved before anything is saved."""

    members: list = field(default_factory=list)  # Person with an active login
    no_login: list = field(default_factory=list)  # (Person, address)
    outside: list = field(default_factory=list)  # address

    @property
    def outside_count(self) -> int:
        return len(self.no_login) + len(self.outside)


def _member(person) -> bool:
    user = getattr(person, "user", None)
    return user is not None and user.is_active


def _person_address(person) -> str:
    from comms import inbox

    address = inbox.normalize_address(person.email)
    if not address and getattr(person, "user", None) is not None:
        address = inbox.normalize_address(person.user.email)
    return address


def plan(kind: str, obj, *, person_ids, outside_text: str, actor) -> Plan:
    from comms import inbox
    from community.models import Person

    ids = []
    for raw in person_ids or []:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            raise _error("Choose people from the list.") from None
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_PEOPLE:
        raise _error(f"Add at most {MAX_PEOPLE} people in one reply.")
    people = list(
        Person.objects.for_user(actor).filter(pk__in=ids).select_related("user")
    )  # scoped: someone the actor may not see is not found
    if len(people) != len(ids):
        raise _error("Choose people from the list.")
    out = Plan()
    seen_person_ids = set()

    def take(person):
        if person.pk in seen_person_ids:
            return
        seen_person_ids.add(person.pk)
        if _member(person):
            out.members.append(person)
            return
        address = _person_address(person)
        if not address:
            raise _error(
                f"{_person_name(person) or 'One of the people'} has no email address in People."
            )
        out.no_login.append((person, address))

    for person in people:
        take(person)
    for address in parse_outside(outside_text):
        known = inbox.people_for_address(address)
        if len(known) == 1:
            # The address of someone in People: they are added as that person.
            take(known[0])
        elif address not in out.outside:
            out.outside.append(address)
    return out


def _issue_outside_code(*, address, kind, subject_id, actor, name="", person=None):
    from comms import inbox

    existing = [c for c in outside_codes(kind, subject_id) if c.address == address]
    if existing:
        return existing[0], False
    for _ in range(5):
        code = inbox.new_code()
        with system_access("outside code issue"):
            if InboxReplyCode.objects.filter(code=code).exists():
                continue
            try:
                with transaction.atomic():
                    row = ThreadOutsideCode.objects.create(
                        code=code,
                        address=address,
                        address_hash=inbox.address_hash(address),
                        name=(name or "").strip()[:100],
                        person=person,
                        subject_kind=kind,
                        subject_id=subject_id,
                        issued_by=actor,
                    )
                return row, True
            except IntegrityError:
                continue
    raise _error("Could not issue a reply code. Try again.")


def _add_participant(person, kind, subject_id, actor):
    with system_access("thread participant add"):
        found = ThreadParticipant.objects.filter(
            person=person, subject_kind=kind, subject_id=subject_id, ended__isnull=True
        ).first()
        if found is not None:
            return found, False
        return (
            ThreadParticipant.objects.create(
                person=person, subject_kind=kind, subject_id=subject_id, added_by=actor
            ),
            True,
        )


def reply(
    kind: str,
    obj,
    *,
    body: str,
    person_ids=(),
    outside_text: str = "",
    outside_name: str = "",
    confirm_outside: bool = False,
    actor,
    request=None,
):
    """Post a reply on the thread (as the board, public) and add the chosen
    people and outside addresses to its conversation; every recipient is
    then sent the reply (``deliver``). ``confirm_outside``: the writer ticked
    that the text goes to outside addresses by plain email."""
    from comms import threads

    policy.require(actor, "thread.recipients", request=request)
    if not may_manage(kind, obj, actor):
        raise _error("Another board member handles this item's messages.")
    who = plan(kind, obj, person_ids=person_ids, outside_text=outside_text, actor=actor)
    if not (who.members or who.outside_count):
        raise _error("Choose at least one person or add an outside address.")
    if who.outside_count:
        if not outside_enabled():
            raise _error(
                "People without a portal login can be added once the Association inbox is "
                "connected (their replies come back to it)."
            )
        if not confirm_outside:
            raise _error(
                "Tick the box to confirm that this reply goes by plain email to the people "
                "outside the portal."
            )
    added_people, added_codes = [], []
    with transaction.atomic():
        for person in who.members:
            row, new = _add_participant(person, kind, obj.pk, actor)
            if new:
                added_people.append(row)
        for person, address in who.no_login:
            row, new = _issue_outside_code(
                address=address, kind=kind, subject_id=obj.pk, actor=actor, person=person
            )
            if new:
                added_codes.append(row)
        for address in who.outside:
            row, new = _issue_outside_code(
                address=address, kind=kind, subject_id=obj.pk, actor=actor, name=outside_name
            )
            if new:
                added_codes.append(row)
        message = threads.post(kind, obj, body=body, internal=False, actor=actor, request=request)
        record_event(
            "thread.recipients_added",
            actor=actor,
            request=request,
            target=obj,
            metadata={
                "kind": kind,
                "object_id": obj.pk,
                "message_id": message.pk,
                "people": len(added_people),
                "person_ids": ",".join(str(p.person_id) for p in added_people),
                "outside": len(added_codes),
                "address_hashes": ",".join(c.address_hash for c in added_codes),
            },
        )
    return message


def end_participant(kind: str, obj, participant_id: int, *, actor, request=None):
    policy.require(actor, "thread.recipients", request=request)
    if not may_manage(kind, obj, actor):
        raise _error("Another board member handles this item's messages.")
    with transaction.atomic(), system_access("thread participant end"):
        row = ThreadParticipant.objects.filter(
            pk=participant_id, subject_kind=kind, subject_id=obj.pk, ended__isnull=True
        ).first()
        if row is None:
            raise Http404
        ThreadParticipantEnd.objects.create(participant=row, ended_by=actor)
    record_event(
        "thread.participant_ended",
        actor=actor,
        request=request,
        target=obj,
        metadata={"kind": kind, "object_id": obj.pk, "person_id": row.person_id},
    )


def revoke_code(kind: str, obj, code_id: int, *, actor, request=None):
    policy.require(actor, "thread.recipients", request=request)
    if not may_manage(kind, obj, actor):
        raise _error("Another board member handles this item's messages.")
    with transaction.atomic(), system_access("outside code revoke"):
        row = ThreadOutsideCode.objects.filter(
            pk=code_id, subject_kind=kind, subject_id=obj.pk, revoked__isnull=True
        ).first()
        if row is None:
            raise Http404
        ThreadOutsideCodeRevoke.objects.create(outside_code=row, revoked_by=actor)
    record_event(
        "thread.outside_revoked",
        actor=actor,
        request=request,
        target=obj,
        metadata={
            "kind": kind,
            "object_id": obj.pk,
            "code_id": row.pk,
            "address_hash": row.address_hash,
        },
    )


# --- Sending a message to the people added ---------------------------------------------------


def _number(kind: str, obj) -> str:
    from comms.threads import LABELS

    number = f"WO-{obj.pk}" if kind == "work_order" else f"#{obj.pk}"
    return f"{LABELS[kind]} {number}"


def conversation_url(kind: str, obj) -> str:
    return settings.PORTAL_BASE_URL + reverse("thread_conversation", args=[kind, obj.pk])


def _may_open_item(kind, obj, user) -> bool:
    from comms import threads

    try:
        threads.subject_for(kind, obj.pk, user)
    except Http404:
        return False
    return True


def _previous(message):
    """The public message just before ``message`` on its thread."""
    from comms.models import ThreadMessage

    with system_access("thread previous message"):
        return (
            ThreadMessage.objects.filter(
                subject_kind=message.subject_kind,
                subject_id=message.subject_id,
                internal=False,
                created_at__lte=message.created_at,
            )
            .exclude(pk=message.pk)
            .select_related("author", "outside_code__person")
            .order_by("-created_at", "-id")
            .first()
        )


def _quote(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) > QUOTE_CHARS:
        text = text[: QUOTE_CHARS - 1].rstrip() + "…"
    return "> " + text


def outside_email(kind: str, obj, message, code: ThreadOutsideCode, rows=None) -> tuple[str, str]:
    """(subject, body) of the plain email an outside recipient gets: who
    wrote (``writer_label``), the text, a short quote of the message before
    it, and how to answer. No address, no home address, no internal note."""
    from comms import threads
    from core.dates import short_date

    subject = f"[{short_name()}] Message about {_number(kind, obj)}"[:200]
    who = writer_label(message, viewer_code=code, rows=rows)
    lines = [f"{who} wrote:", "", message.body.strip(), ""]
    previous = _previous(message)
    if previous is not None:
        earlier = writer_label(previous, viewer_code=code, rows=rows)
        when = short_date(timezone.localdate(previous.created_at))
        lines += ["----", f"Earlier message ({earlier}, {when}):", _quote(previous.body), ""]
    lines += [
        "To answer, reply to this email. Your reply is added to the conversation and read by "
        f"{threads.board_voice(capitalized=False)}.",
        "This email was sent to you alone: everyone in the conversation gets their own copy, "
        "and no one's email address is shown to anyone else.",
        "",
        "-- ",
        settings.SITE_NAME,
    ]
    return subject, "\n".join(lines)


def member_notice(kind: str, obj, *, link: str) -> tuple[str, str]:
    """The portal notice for a member added to the conversation: never the
    text, never who wrote it (0.60.0)."""
    name = _number(kind, obj)
    subject = f"[{short_name()}] Conversation about {name}: new message"[:200]
    body = (
        f"There is a new message in a conversation you were added to: {name}.\n\n"
        "What to do: Read it on the page and reply there if you need to. You can also reply "
        "to this email: your reply is added to the conversation.\n\n"
        f"Open it (sign-in required):\n{link}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


def deliver(kind: str, obj, message) -> int:
    """Send a new public message to the people the board added to its
    thread: participants a portal notice, outside addresses a plain email
    with the text (one email per recipient). Returns how many were sent.
    The writer never gets their own message; internal notes go to no one."""
    if kind not in RECIPIENT_KINDS or message.internal or obj is None:
        return 0
    from comms import thread_anonymity, threads

    members = participants(kind, obj.pk)
    codes = outside_codes(kind, obj.pk)
    if not members and not codes:
        return 0
    sent = 0
    # Owner side already told of a board reply (``notify_owner_side``).
    already = set()
    if threads.is_board_message(message):
        already = threads._who_can_open(kind, obj, threads._owner_side_emails(kind, obj))
    for row in members:
        user = row.person.user
        if user is None or not user.is_active or user.pk == message.author_id:
            continue
        if user.email in already:
            continue
        if _may_open_item(kind, obj, user):
            link = threads._link(kind, obj) + f"#msg-{message.pk}"
        else:
            link = conversation_url(kind, obj) + f"#msg-{message.pk}"
        subject, body = member_notice(kind, obj, link=link)
        _send_member(kind, obj, user, row.person, subject, body, link)
        with system_access("thread delivery"):
            ThreadDelivery.objects.create(
                message=message, participant=row, how=ThreadDeliveryHow.PORTAL_NOTICE
            )
        sent += 1
    rows = thread_anonymity.rows_for(kind, obj.pk)
    for code in codes:
        if message.outside_code_id == code.pk:
            continue
        subject, body = outside_email(kind, obj, message, code, rows=rows)
        _send_outside(kind, obj, code, subject, body)
        with system_access("thread delivery"):
            ThreadDelivery.objects.create(
                message=message, outside_code=code, how=ThreadDeliveryHow.EMAIL_TEXT
            )
        sent += 1
    return sent


def _send_member(kind, obj, user, person, subject, body, link):
    from comms import inbox
    from comms.notify import send_update

    reply_to = {}
    if inbox.feature_on() and inbox.configured_reply_address():
        address = inbox.reply_address(person, kind, obj.pk)
        if address:
            reply_to[user.email] = address
    send_update(
        {user.email},
        subject=subject,
        body=body,
        link=link,
        area="Requests and discussions",
        reply_to=reply_to,
        about=(inbox.thread_about(kind), obj.pk),
    )


def _send_outside(kind, obj, code, subject, body):
    """One plain email to one outside address, after the transaction
    commits, with its own reply code as Reply-To."""
    from comms import inbox

    address, reply = code.address, outside_reply_address(code)
    about = (inbox.thread_about(kind), obj.pk)

    def go():
        from django.core.mail import EmailMessage

        from core.email import mail_about

        with mail_about(*about):
            EmailMessage(subject, body, None, [address], reply_to=[reply] if reply else None).send(
                fail_silently=True
            )

    transaction.on_commit(go)


def after_message(kind: str, obj, message) -> None:
    """Called after every new message on a thread (typed, emailed, added
    from the Inbox); a failed email never undoes the message."""
    if message is None or message.internal or kind not in RECIPIENT_KINDS:
        return
    try:
        deliver(kind, obj, message)
    except Exception as exc:  # the message is on the thread; only an email failed
        logger.warning("thread.deliver_failed", extra={"exc_type": type(exc).__name__})


# --- Outside replies arriving (comms.inbox_match) --------------------------------------------


def match_outside(parsed, code: ThreadOutsideCode, out, *, by_id=None, now=None):
    """The three-part match for an outside code: the code points to its own
    thread only (a message ID for another thread fails), the sender is the
    address the code was issued for, the mail server confirmed it; the code
    is not revoked or lapsed; the hourly limit holds. ``out`` is the
    ``inbox_match.Match`` to fill."""
    from comms import inbox, inbox_match, threads
    from comms.models import InboxHold

    out.outside_code = code
    out.kind, out.subject_id = code.subject_kind, code.subject_id
    out.person = code.person
    if by_id is not None and (by_id.kind, by_id.subject_id) != (code.subject_kind, code.subject_id):
        out.hold = InboxHold.NO_MATCH
        return out
    if code.subject_kind not in RECIPIENT_KINDS or not code_valid(code, now):
        out.hold = InboxHold.NO_MATCH  # revoked or lapsed: nobody's code any more
        return out
    if inbox.normalize_address(parsed.sender_address) != code.address:
        out.hold = InboxHold.UNKNOWN_SENDER
        return out
    if not parsed.auth.checked:
        out.hold = InboxHold.NOT_CHECKED
        return out
    with system_access("outside reply subject"):
        obj = threads._model(code.subject_kind).objects.filter(pk=code.subject_id).first()
    if obj is None:
        out.hold = InboxHold.NO_MATCH
        return out
    if (
        inbox_match.recent_landed(inbox.address_hash(parsed.sender_address), now)
        >= inbox.RATE_PER_HOUR
    ):
        out.hold = InboxHold.RATE_LIMIT
        return out
    out.user, out.internal, out.subject = None, False, obj
    out.after_closed = inbox_match._closed(obj)
    return out


# --- The board side's view of who is on the thread -------------------------------------------


def panel(kind: str, obj, user) -> dict:
    """What the thread's "People in this conversation" box shows."""
    from comms import thread_anonymity

    manage = may_manage(kind, obj, user)
    board_side = False
    from comms import threads

    if kind in RECIPIENT_KINDS:
        board_side = threads.access(kind, obj, user).read_internal
    codes = outside_codes(kind, obj.pk) if kind in RECIPIENT_KINDS else []
    out = {
        "enabled": kind in RECIPIENT_KINDS,
        "manage": manage,
        "board_side": board_side,
        "outside_count": len(codes),
        "anonymous": thread_anonymity.is_on(kind, obj.pk) if kind in RECIPIENT_KINDS else False,
        "can_anonymous": thread_anonymity.may_switch(kind, obj, user),
        "anonymous_pending": bool(
            kind in RECIPIENT_KINDS and thread_anonymity.pending_off(kind, obj.pk)
        )
        if board_side
        else False,
        "outside_enabled": outside_enabled(),
    }
    if board_side:
        out["participants"] = participants(kind, obj.pk)
        out["codes"] = [(c, board_side_outside_label(c)) for c in codes]
    if manage:
        from community.models import Person

        on_thread = {p.person_id for p in out.get("participants", [])}
        out["choices"] = [
            p
            for p in Person.objects.for_user(user).order_by("display_name", "pk")[:500]
            if p.pk not in on_thread
        ]
    return out


def conversation_for(kind: str, pk: int, user):
    """The item behind a participant's conversation page: only for a
    current participant (404 otherwise, the same as out of scope)."""
    from comms import threads

    if kind not in RECIPIENT_KINDS or not is_participant(kind, pk, user):
        raise Http404
    with system_access("thread conversation"):
        obj = threads._model(kind).objects.filter(pk=pk).first()
    if obj is None:
        raise Http404
    return obj
