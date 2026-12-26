"""Where an inbound email goes (association inbox, part 1, 0.70.0).

``classify`` decides, from a parsed email alone, whether it is imported at all
and where it waits; ``match`` decides whether it lands on a thread. An email
lands on a thread only when all three hold:

1. its reply code (``board+<code>@``) or a message ID it replies to points to
   a thread; a code and a message ID that point to different threads, or a
   code that does not exist, point nowhere;
2. the sender is an address the portal knows for the person that code (or
   that outgoing email) was issued to; a forwarded reply from someone else
   fails here;
3. the receiving mail server confirmed the sender (SPF, DKIM, DMARC from its
   own Authentication-Results header).

Then the person must be able to post on that thread in the portal (a login,
not view-only, not a tenant on an ARC request, not a former owner), and the
sender must not have put more than 20 emails on threads in the last hour.
Any "no" leaves the email in the Inbox with the reason (``InboxHold``);
nothing is ever dropped.
"""

from __future__ import annotations

import datetime
import hmac
from dataclasses import dataclass

from django.http import Http404
from django.utils import timezone

from comms import inbox
from comms.inbox_parse import Parsed
from comms.models import InboxHold, InboxTopicKind, OutgoingEmail
from core.scoping import system_access

# States after which an item counts as closed ("Reply after the item closed").
CLOSED_STATES = frozenset(
    {
        "resolved",
        "closed",
        "withdrawn",
        "approved",
        "approved_with_conditions",
        "denied",
        "appeal_decided",
        "cured",
        "upheld",
        "dismissed",
        "done",
        "complete",
        "completed",
        "cancelled",
    }
)
# Thread kinds an emailed reply may land on (spec: requests, ARC requests,
# notices and work orders; committee discussions stay in the portal). 0.72.0:
# replies to a committee's emails land on that person's conversation with the
# committee (``committee_mail``), never on a board thread.
EMAIL_KINDS = frozenset({"request", "arc", "violation", "work_order", "committee_mail"})
# Threads with a board side, where a staff member's emailed reply posts as
# their public reply or waits for them to confirm it (D185, 0.86.0).
STAFF_REPLY_KINDS = frozenset({"request", "arc", "violation", "work_order"})


@dataclass
class Route:
    """Where the reader puts an email: not imported at all (``skip``), or
    imported with a topic and, for a reply, the thread and person it names."""

    skip: str = ""  # "", "not_addressed", "blocked"
    to_address: str = ""
    topic: object = None  # InboxTopicAddress
    topic_kind: str = ""
    code: str = ""
    is_reply_address: bool = False


@dataclass
class Match:
    hold: str = InboxHold.NONE  # "" when it lands on the thread
    kind: str = ""
    subject_id: int | None = None
    person: object = None
    user: object = None
    internal: bool = False
    # D185: a staff member's own emailed reply that passed every check
    # (posted as their public reply, written with their powers).
    staff_reply: bool = False
    after_closed: bool = False
    reply_code: object = None
    outgoing: object = None
    subject: object = None
    # 0.73.0 (D-MULTI-REPLY): an outside address's own reply code.
    outside_code: object = None
    stop: bool = False  # the outside address asked to stop (filed, code revoked)


# --- What is imported ------------------------------------------------------------------------


def _topics() -> dict:
    from comms.models import InboxTopicAddress

    return {t.local_part: t for t in InboxTopicAddress.objects.filter(active=True)}


def blocked(address: str) -> bool:
    from comms.models import InboxBlockedSender

    address = inbox.normalize_address(address)
    domain = address.rpartition("@")[2]
    if not address:
        return False
    hashes = [inbox.address_hash(address)]
    if domain:
        hashes.append(inbox.address_hash("@" + domain))
    return InboxBlockedSender.objects.filter(
        value_hash__in=hashes, unblocked_at__isnull=True
    ).exists()


def classify(parsed: Parsed, *, topics: dict | None = None) -> Route:
    """Imported only when sent to the reply address (``board@``), a reply
    address with a code (``board+<code>@``) or an active topic address at
    the reply address's domain; never from a blocked sender."""
    base = inbox.configured_reply_address()
    local, _, domain = base.partition("@")
    if not (local and domain):
        return Route(skip="not_configured")
    topics = _topics() if topics is None else topics
    route = None
    # A reply address with a code wins, then a topic address, then board@.
    for addr in parsed.recipients:
        code = inbox.code_in(addr)
        if code:
            route = Route(to_address=addr, code=code, is_reply_address=True)
            break
    if route is None:
        for addr in parsed.recipients:
            got_local, _, got_domain = addr.partition("@")
            if got_domain != domain:
                continue
            topic = topics.get(got_local)
            if topic is not None:
                route = Route(to_address=addr, topic=topic, topic_kind=topic.kind)
                break
    if route is None:
        for addr in parsed.recipients:
            got_local, _, got_domain = addr.partition("@")
            head = got_local.partition("+")[0]
            if got_domain == domain and head == local:
                # board@ itself (or board+<not a code>@): the general topic,
                # or the topic the board listed for it.
                topic = topics.get(local)
                route = Route(
                    to_address=addr,
                    topic=topic,
                    topic_kind=topic.kind if topic else InboxTopicKind.GENERAL,
                    is_reply_address=True,
                )
                break
    if route is None:
        return Route(skip="not_addressed")
    if blocked(parsed.sender_address):
        return Route(skip="blocked")
    return route


# --- Does it land on a thread ----------------------------------------------------------------


def _outgoing_for(references: list[str]):
    """The first outgoing email this one replies to, by the token in its
    Message-ID (core.email puts the signed bounce token there)."""
    from comms import bounces

    for ref in references:
        for found in bounces.TOKEN_RE.finditer(ref):
            code, stamp, addr, sig = found.groups()
            if not hmac.compare_digest(bounces._sign(f"{code}{stamp}.{addr}"), sig):
                continue
            token = f"{code}{stamp}.{addr}.{sig}"
            with system_access("inbox reply by message id"):
                outgoing = OutgoingEmail.objects.filter(ref=token).first()
            if outgoing is not None:
                return outgoing
    return None


def _closed(obj) -> bool:
    return str(getattr(obj, "state", "") or "").lower() in CLOSED_STATES


def _posting(kind: str, subject_id: int, user):
    """(may post, internal) for ``user`` on that thread, through the
    thread's own scoping and rules (comms.threads)."""
    from comms import threads

    try:
        obj = threads.subject_for(kind, subject_id, user)
    except Http404:
        # Someone the board added to the conversation (0.73.0): public only.
        from comms import thread_people

        if not thread_people.is_participant(kind, subject_id, user):
            return None, False, False
        return thread_people.conversation_for(kind, subject_id, user), True, False
    acc = threads.access(kind, obj, user)
    if not acc.post:
        return obj, False, False
    # 0.86.0 (D185, owner 2026-12-08): "a reply is a reply and should be seen
    # by all". An emailed reply is never an internal note: a staff member's
    # lands as their public reply (``_staff_writer``), or waits for them.
    return obj, True, acc.post_internal


def _staff_writer(kind: str, subject_id: int, person):
    """(thread item, login) when the person a staff thread email went to is,
    today, staff on that thread through the thread's own rules: their login
    is active, the item is in their scope and they may post internal notes
    there (never on their own matter, D65: then they are the owner side).
    Otherwise None: a former staff member, someone recused, or no login."""
    from comms import threads

    user = getattr(person, "user", None) if person is not None else None
    if user is None or not user.is_active or kind not in STAFF_REPLY_KINDS:
        return None
    try:
        obj = threads.subject_for(kind, subject_id, user)
    except Http404:
        return None
    if not threads.access(kind, obj, user).post_internal:
        return None
    return obj, user


def recent_landed(sender_hash: str, now=None) -> int:
    from comms.models import InboxAction, InboxActionKind

    since = (now or timezone.now()) - datetime.timedelta(hours=1)
    # Every landing, automatic or from the Inbox, records one action.
    with system_access("inbox rate limit"):
        return InboxAction.objects.filter(
            email__sender_hash=sender_hash,
            at__gte=since,
            kind__in=[InboxActionKind.ADD_TO_ITEM, InboxActionKind.CONFIRM_ADD],
        ).count()


def match(parsed: Parsed, route: Route, *, now=None) -> Match:
    """The three-part match (module docstring). ``route`` from ``classify``."""
    reply_code = inbox.code_record(route.code) if route.code else None
    outgoing = _outgoing_for(parsed.references)
    out = Match(reply_code=reply_code, outgoing=outgoing)
    if route.code and reply_code is None:
        # An outside address's own code (0.73.0, D-MULTI-REPLY): valid only
        # for mail from that address and only for its thread.
        from comms import thread_people

        outside = thread_people.outside_code_record(route.code)
        if outside is not None:
            by_id = inbox.thread_of_about(outgoing.about) if outgoing is not None else None
            return thread_people.match_outside(parsed, outside, out, by_id=by_id, now=now)
        out.hold = InboxHold.NO_MATCH  # a code nobody was issued
        return out
    by_code = inbox.Thread(reply_code.subject_kind, reply_code.subject_id) if reply_code else None
    by_id = inbox.thread_of_about(outgoing.about) if outgoing is not None else None
    if outgoing is not None and inbox.is_vote_about(outgoing.about) and by_code is None:
        out.hold = InboxHold.VOTE_REPLY
        return out
    if by_code and by_id and by_code != by_id:
        out.hold = InboxHold.NO_MATCH  # a code from another thread
        return out
    thread = by_code or by_id
    if thread is None:
        known = inbox.people_for_address(parsed.sender_address)
        if route.topic is not None or route.topic_kind:
            out.hold = InboxHold.TOPIC if known else InboxHold.OTHER
        else:
            out.hold = InboxHold.OTHER
        return out
    out.kind, out.subject_id = thread.kind, thread.subject_id
    person = reply_code.person if reply_code else outgoing.person
    out.person = person
    if person is None or thread.kind not in EMAIL_KINDS:
        out.hold = InboxHold.CANNOT_POST if person is not None else InboxHold.NO_MATCH
        return out
    staff = _staff_writer(thread.kind, thread.subject_id, person)
    if staff is not None:
        return _staff_match(parsed, person, staff, out, now=now)
    # 2. A sender address known for the person the code was issued to.
    if parsed.sender_address not in inbox.known_addresses(person):
        out.hold = InboxHold.UNKNOWN_SENDER
        return out
    # 3. The receiving server confirmed the sender.
    if not parsed.auth.checked:
        out.hold = InboxHold.NOT_CHECKED
        return out
    user = getattr(person, "user", None)
    if user is None or not user.is_active:
        out.hold = InboxHold.CANNOT_POST
        return out
    obj, may_post, _staff = _posting(thread.kind, thread.subject_id, user)
    if not may_post:
        out.hold = InboxHold.CANNOT_POST
        return out
    if recent_landed(inbox.address_hash(parsed.sender_address), now) >= inbox.RATE_PER_HOUR:
        out.hold = InboxHold.RATE_LIMIT
        return out
    # The person is not staff on this thread (``_staff_writer`` came first):
    # never an internal note from an email.
    out.user, out.internal, out.subject = user, False, obj
    out.after_closed = _closed(obj)
    return out


def own_staff_address(address: str, person) -> bool:
    """Whether ``address`` is the staff member's own and only theirs (0.86.0
    security review M2): their login's address, which they confirmed when
    they signed up (a contact method has no record of who confirmed it: the
    board or the manager may have added it), and no other person's address
    anywhere in the portal (``people_for_address`` is exactly them)."""
    address = inbox.normalize_address(address)
    user = getattr(person, "user", None)
    if not address or user is None or inbox.normalize_address(user.email) != address:
        return False
    return [p.pk for p in inbox.people_for_address(address)] == [person.pk]


def to_the_board_alone(outgoing) -> bool:
    return (getattr(outgoing, "about", "") or "").startswith("arc_appeal:")


def _staff_match(parsed: Parsed, person, staff, out: Match, *, now=None) -> Match:
    """A reply to a thread email sent to a staff member (D185). It posts as
    their public reply only when the receiving server confirmed the sender
    and the sender address is one the portal knows for that staff member;
    anything else (a forged or look-alike address, a display name that only
    looks right, a forwarded copy sent on by someone else, more than 20 in an
    hour, an address shared with someone else or not their own login's,
    more than one sender) is held for that staff member to confirm in the
    portal, never posted by itself. Internal notes are written only in the
    portal."""
    obj, user = staff
    own = own_staff_address(parsed.sender_address, person)
    too_many = recent_landed(inbox.address_hash(parsed.sender_address), now) >= inbox.RATE_PER_HOUR
    # The appeal notice goes to the board alone and says nothing of the owner reading a
    # reply: whoever wrote one decides in the portal whether it goes on the thread.
    to_board = to_the_board_alone(out.outgoing)
    if not own or not parsed.auth.checked or too_many or to_board:
        out.hold = InboxHold.STAFF_CONFIRM
        return out
    out.user, out.internal, out.subject = user, False, obj
    out.staff_reply = True
    out.after_closed = _closed(obj)
    return out
