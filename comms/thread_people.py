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
from django.db.models import F, OuterRef, Subquery
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    DiscardWhy,
    InboxReplyCode,
    RevokeWhy,
    ThreadDelivery,
    ThreadDeliveryHow,
    ThreadDeliveryOutcome,
    ThreadMessageDiscard,
    ThreadOutsideCode,
    ThreadOutsideCodeRevoke,
    ThreadParticipant,
    ThreadParticipantEnd,
)
from core import policy
from core.locks import lock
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
FORMER_LABEL = "Former owner"
# Review F6 (owner 2026-12-04): at most this many outside addresses on one
# thread, and this many new ones added by one person in a day.
MAX_OUTSIDE_PER_THREAD = 20
MAX_OUTSIDE_PER_ACTOR_DAY = 30
# Owner 2026-12-04 (review F4): only a board member adds people to these.
NOTICE_KINDS = ("arc", "violation")
# A notice still open when the home is sold goes to the new owner.
CARRIED_KINDS = frozenset({"violation"})
STOP_WORDS = frozenset({"stop", "unsubscribe"})


def _error(text: str):
    from comms.threads import ThreadError

    return ThreadError(text)


# --- Who is on a thread ----------------------------------------------------------------------


def owners_changed_at(lot_id: int, now=None) -> datetime.datetime | None:
    """When the home's present owners took over from earlier ones: the start
    of their account's first day, or when the change was recorded if that was
    later. None while the first owners on record have it, before a change
    dated ahead, and when nobody owns it today. Owners who stay on the deed
    keep the account, so adding or removing a co-owner is not a change."""
    from community.models import Account

    now = now or timezone.now()
    today = timezone.localdate(now)
    with system_access("home's present owners since"):
        accounts = list(
            Account.objects.filter(lot_id=lot_id)
            .order_by("opened_on", "id")
            .values_list("opened_on", "closed_on", "created_at")
        )
    for i in range(len(accounts) - 1, 0, -1):  # never the first: nobody came before it
        opened, closed, recorded = accounts[i]
        if opened <= today and (closed is None or closed > today):
            first = datetime.datetime.combine(
                opened, datetime.time.min, tzinfo=timezone.get_current_timezone()
            )
            return max(first, recorded)
    return None


def _split_by_owners(kind: str, subject_id: int, rows: list, added_at, now=None):
    """(still on the thread, no longer on it) of the people the board added.

    A notice stays with the home, so its conversation goes on with whoever
    owns the home. People were added to talk with the owners of that time:
    once the home has other owners they are off it, and so is a co-owner who
    has left the deed since; the board adds again anyone the conversation
    needs (a contractor, say). Today's owners and household keep their place.
    Requests, ARC requests and work orders never pass to a new owner."""
    if kind not in CARRIED_KINDS or not rows:
        return rows, []
    from comms import threads
    from community.models import AccountContact, Ownership

    today = timezone.localdate(now)
    with system_access("thread people and the home's owners"):
        lot_id = (
            threads._model(kind).objects.filter(pk=subject_id).values_list("lot_id", flat=True)
        ).first()
        since = owners_changed_at(lot_id, now) if lot_id else None
        people = {r.person_id for r in rows if r.person_id}
        # Someone added while on the deed who has left it since, whoever stays.
        left = dict(
            Ownership.objects.filter(
                lot_id=lot_id,
                person_id__in=people,
                end_date__gt=F("start_date"),
                end_date__lte=today,
            )
            .order_by("end_date")
            .values_list("person_id", "end_date")
        )

        def stale(row) -> bool:
            at, end = added_at(row), left.get(row.person_id)
            return (since is not None and at < since) or (
                end is not None and timezone.localdate(at) < end
            )

        if not any(stale(r) for r in rows):
            return rows, []
        home = set(
            Ownership.objects.active(today)
            .filter(lot_id=lot_id, person_id__in=people)
            .values_list("person_id", flat=True)
        ) | set(
            AccountContact.objects.active(today)
            .filter(account__lot_id=lot_id, person_id__in=people)
            .values_list("person_id", flat=True)
        )
    on, off = [], []
    for r in rows:
        (off if stale(r) and r.person_id not in home else on).append(r)
    return _newest(on), [r for r in _newest(off) if _who(r) not in {_who(o) for o in on}]


def _who(row):
    """Whom a row is for: an outside code's address, or the member."""
    return getattr(row, "address", "") or row.person_id


def _newest(rows: list) -> list:
    """One row for each person or address, the newest: the board may add
    someone again after the home's owners changed, beside their old row."""
    last = {_who(r): r.pk for r in sorted(rows, key=lambda r: r.pk)}
    return [r for r in rows if last[_who(r)] == r.pk]


def _split_participants(kind: str, subject_id: int, now=None):
    with system_access("thread participants"):
        rows = list(
            ThreadParticipant.objects.filter(
                subject_kind=kind, subject_id=subject_id, ended__isnull=True
            ).select_related("person__user")
        )
    return _split_by_owners(kind, subject_id, rows, lambda r: r.added_at, now)


def participants(kind: str, subject_id: int) -> list[ThreadParticipant]:
    """The portal members the board added and has not taken off, for the
    home's present owners (``_split_by_owners``)."""
    return _split_participants(kind, subject_id)[0]


def is_participant(kind: str, subject_id: int, user) -> bool:
    person_id = getattr(policy.roles_for(user), "person_id", None) if user else None
    if not person_id or kind not in RECIPIENT_KINDS:
        return False
    with system_access("thread participant check"):
        rows = list(
            ThreadParticipant.objects.filter(
                subject_kind=kind, subject_id=subject_id, person_id=person_id, ended__isnull=True
            )
        )
    return bool(_split_by_owners(kind, subject_id, rows, lambda r: r.added_at)[0])


def _last_sent_query():
    """The newest email actually handed to the relay for a code (review
    F12: a failed, bouncing or testers-only send never renews the lapse)."""
    return Subquery(
        ThreadDelivery.objects.filter(
            outside_code=OuterRef("pk"), outcome=ThreadDeliveryOutcome.SENT
        )
        .order_by("-sent_at")
        .values("sent_at")[:1]
    )


def _fresh(code, last, now) -> bool:
    start = max(last, code.issued_at) if last else code.issued_at
    return (now or timezone.now()) - start <= datetime.timedelta(days=OUTSIDE_CODE_DAYS)


def code_valid(code: ThreadOutsideCode | None, now=None) -> bool:
    """Not revoked, an email went to it within ``OUTSIDE_CODE_DAYS``, and
    given for the home's present owners (``_split_by_owners``)."""
    if code is None:
        return False
    with system_access("outside code valid"):
        row = (
            ThreadOutsideCode.objects.filter(pk=code.pk, revoked__isnull=True)
            .annotate(last=_last_sent_query())
            .values_list("last", flat=True)
        )
        found = list(row)
    if not found or not _fresh(code, found[0], now):
        return False
    return bool(
        _split_by_owners(code.subject_kind, code.subject_id, [code], lambda c: c.issued_at, now)[0]
    )


def _split_codes(kind: str, subject_id: int, now=None):
    with system_access("thread outside codes"):
        rows = list(
            ThreadOutsideCode.objects.filter(
                subject_kind=kind, subject_id=subject_id, revoked__isnull=True
            )
            .annotate(last=_last_sent_query())
            .select_related("person")
        )
    rows = [c for c in rows if _fresh(c, c.last, now)]
    return _split_by_owners(kind, subject_id, rows, lambda c: c.issued_at, now)


def outside_codes(kind: str, subject_id: int, now=None) -> list[ThreadOutsideCode]:
    """The outside addresses still on the thread (valid codes), read together
    (review F15)."""
    return _split_codes(kind, subject_id, now)[0]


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
    if message.author_id in former_owner_user_ids(rows, message.subject_kind, message.subject_id):
        return FORMER_LABEL  # owner 2026-12-04 (review F8): never a former owner's name
    return display_name(message.author) or "A homeowner"


def former_owner_user_ids(rows, kind: str, subject_id: int) -> frozenset:
    """Logins of people who owned the item's home and no longer do (read
    once per thread, kept on ``rows``)."""
    cached = getattr(rows, "_former_owners", None)
    if cached is not None:
        return cached
    from comms import threads
    from community.models import Ownership

    found: frozenset = frozenset()
    if kind in ("request", "arc", "violation"):
        with system_access("thread former owners"):
            lot_id = (
                threads._model(kind)
                .objects.filter(pk=subject_id)
                .values_list("lot_id", flat=True)
                .first()
            )
            if lot_id:
                current = set(
                    Ownership.objects.active()
                    .filter(lot_id=lot_id)
                    .values_list("person_id", flat=True)
                )
                found = frozenset(
                    uid
                    for pid, uid in Ownership.objects.filter(
                        lot_id=lot_id, end_date__isnull=False
                    ).values_list("person_id", "person__user_id")
                    if uid and pid not in current
                )
    if rows is not None:
        rows._former_owners = found
    return found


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
    if kind in NOTICE_KINDS and not policy.can(user, "thread.recipients_notices"):
        return False
    return threads.access(kind, obj, user).post_internal


def item_closed(obj) -> bool:
    """Closed items take no posts from added people (review F7), as for the
    owner side."""
    from comms import inbox_match

    return inbox_match._closed(obj)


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
        refuse_address(address)
        if address not in out:
            out.append(address)
    if len(out) > MAX_OUTSIDE:
        raise _error(f"Add at most {MAX_OUTSIDE} outside addresses in one reply.")
    return out


def _own_domains() -> set[str]:
    """The association's own mail domains: the reply address's and the
    portal's sending (From) address's (review F11)."""
    from email.utils import parseaddr

    from comms import inbox
    from core.email import default_from

    found = {inbox.configured_reply_address().rpartition("@")[2]}
    found.add(inbox.normalize_address(parseaddr(default_from() or "")[1]).rpartition("@")[2])
    found.discard("")
    return found


def refuse_address(address: str) -> None:
    """Never the association's own domains, never a sender blocked in the
    inbox (their replies would never be read)."""
    from comms import inbox_match

    if address.rpartition("@")[2] in _own_domains():
        raise _error("The association's own addresses cannot be added.")
    with system_access("outside address block check"):
        if inbox_match.blocked(address):
            raise _error("One of the addresses is blocked in the Inbox; unblock it first.")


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
        refuse_address(address)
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
    found = next((p for p in participants(kind, subject_id) if p.person_id == person.pk), None)
    if found is not None:
        return found, False
    with system_access("thread participant add"):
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
    if kind in NOTICE_KINDS:
        policy.require(actor, "thread.recipients_notices", request=request)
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
                "Check the box to confirm that this reply goes by plain email to the people "
                "outside the portal."
            )
        _check_caps(kind, obj, who, actor)
    if (outside_name or "").strip() and len(who.outside) != 1:
        # Review F9: one name for several addresses would mix up who said what.
        raise _error("Give a name only when you add exactly one outside address.")
    added_people, added_codes = [], []
    with transaction.atomic():
        # Two replies at once never add the same person or address twice: a
        # second row would keep them on the thread after they were removed.
        lock(ThreadParticipant, f"{kind}:{obj.pk}")
        if who.outside_count:
            # Counted again while nobody else adds one here or by this person.
            lock(ThreadOutsideCode, f"by:{actor.pk}")
            _check_caps(kind, obj, who, actor)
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


def _check_caps(kind, obj, who, actor) -> None:
    """Review F6: at most ``MAX_OUTSIDE_PER_THREAD`` outside addresses on a
    thread and ``MAX_OUTSIDE_PER_ACTOR_DAY`` new ones a day per person."""
    current = {c.address for c in outside_codes(kind, obj.pk)}
    new = {a for _p, a in who.no_login} | set(who.outside)
    new -= current
    if len(current) + len(new) > MAX_OUTSIDE_PER_THREAD:
        raise _error(
            f"A conversation can have at most {MAX_OUTSIDE_PER_THREAD} people outside the portal."
        )
    since = timezone.now() - datetime.timedelta(days=1)
    with system_access("outside daily cap"):
        today = ThreadOutsideCode.objects.filter(issued_by=actor, issued_at__gte=since).count()
    if today + len(new) > MAX_OUTSIDE_PER_ACTOR_DAY:
        raise _error(
            f"You can add at most {MAX_OUTSIDE_PER_ACTOR_DAY} outside addresses a day. Ask "
            "another board member or try again tomorrow."
        )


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
        # Every row still open for them: they stay off if they join the home later.
        for each in ThreadParticipant.objects.filter(
            person_id=row.person_id, subject_kind=kind, subject_id=obj.pk, ended__isnull=True
        ):
            ThreadParticipantEnd.objects.create(participant=each, ended_by=actor)
    record_event(
        "thread.participant_ended",
        actor=actor,
        request=request,
        target=obj,
        metadata={"kind": kind, "object_id": obj.pk, "person_id": row.person_id},
    )


def _open_codes(code: ThreadOutsideCode) -> list[ThreadOutsideCode]:
    """Every code of this address on this thread not revoked yet, ``code`` with them."""
    return list(
        ThreadOutsideCode.objects.filter(
            address=code.address,
            subject_kind=code.subject_kind,
            subject_id=code.subject_id,
            revoked__isnull=True,
        )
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
        for each in _open_codes(row):
            ThreadOutsideCodeRevoke.objects.create(
                outside_code=each, revoked_by=actor, why=RevokeWhy.BOARD
            )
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


def _previous(message, *, since=None):
    """The public message just before ``message`` on its thread, never a
    discarded one; ``since``: none written before it (review F3, owner
    2026-12-04: outside people are quoted only what was written after they
    were added)."""
    from comms.models import ThreadMessage

    with system_access("thread previous message"):
        rows = (
            ThreadMessage.objects.filter(
                subject_kind=message.subject_kind,
                subject_id=message.subject_id,
                internal=False,
                created_at__lte=message.created_at,
                discarded__isnull=True,
            )
            .exclude(pk=message.pk)
            .select_related("author", "outside_code__person")
        )
        if since is not None:
            rows = rows.filter(created_at__gte=since)
        return rows.order_by("-created_at", "-id").first()


def _quote(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) > QUOTE_CHARS:
        text = text[: QUOTE_CHARS - 1].rstrip() + "\u2026"
    return "> " + text


def stop_link(code: ThreadOutsideCode) -> str:
    """A mailto link that asks the portal to stop (review F6): an email to
    the code's own reply address with the subject STOP. No page: nothing
    outside sign-in is open to anonymous visitors (D79)."""
    address = outside_reply_address(code)
    return f"mailto:{address}?subject=STOP" if address else ""


def outside_email(kind: str, obj, message, code: ThreadOutsideCode, rows=None) -> tuple[str, str]:
    """(subject, body) of the plain email an outside recipient gets: who
    wrote (``writer_label``), the text, a short quote of the message before
    it (only one written since they were added), how to answer and how to
    stop. No address, no home address, no internal note."""
    from comms import threads
    from core.dates import short_date

    subject = f"[{short_name()}] Message about {_number(kind, obj)}"[:200]
    who = writer_label(message, viewer_code=code, rows=rows)
    lines = [f"{who} wrote:", "", message.body.strip(), ""]
    previous = _previous(message, since=code.issued_at)
    if previous is not None:
        earlier = writer_label(previous, viewer_code=code, rows=rows)
        when = short_date(timezone.localdate(previous.created_at))
        lines += ["----", f"Earlier message ({earlier}, {when}):", _quote(previous.body), ""]
    lines += [
        "To answer, reply to this email. Your reply is added to the conversation and read by "
        f"{threads.board_voice(capitalized=False)}.",
        "This email was sent to you alone: everyone in the conversation gets their own copy, "
        "and no one's email address is shown to anyone else.",
    ]
    link = stop_link(code)
    if link:
        lines += [
            "To stop emails from this conversation, reply with the word STOP as the subject, "
            f"or use this link: {link}",
        ]
    lines += ["", "-- ", settings.SITE_NAME]
    return subject, "\n".join(lines)


def member_notice(kind: str, obj, *, link: str) -> tuple[str, str]:
    """The portal notice for a member added to the conversation: never the
    text, never who wrote it (0.60.0)."""
    name = _number(kind, obj)
    subject = f"[{short_name()}] Conversation about {name}: new message"[:200]
    body = (
        f"There is a new message in {name}, a conversation you were added to.\n\n"
        "What to do: Read it on the page and reply there if you need to. You can also reply "
        "to this email: your reply is added to the conversation.\n\n"
        f"Read it (sign in first):\n{link}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


def _from_added_person(kind: str, obj, message) -> bool:
    """Written by an outside address or by someone the board added."""
    if message.outside_code_id:
        return True
    if message.author_id is None:
        return False
    person_id = getattr(policy.roles_for(message.author), "person_id", None)
    if not person_id:
        return False
    with system_access("thread participant writer"):
        return ThreadParticipant.objects.filter(
            subject_kind=kind, subject_id=obj.pk, person_id=person_id
        ).exists()


def deliver(kind: str, obj, message) -> int:
    """Send a new public message to the people the board added to its
    thread: participants a portal notice, outside addresses a plain email
    with the text (one email per recipient). A message from an outside
    address or an added person also tells the item's own owner side, with
    the usual notice and no text (review F13). Returns how many were sent.
    The writer never gets their own message; internal notes go to no one."""
    if kind not in RECIPIENT_KINDS or message.internal or obj is None:
        return 0
    from comms import thread_anonymity, threads

    members = participants(kind, obj.pk)
    codes = outside_codes(kind, obj.pk)
    if not members and not codes:
        return 0
    sent = 0
    already = set()
    if threads.is_board_message(message):
        # Owner side already told of a board reply (``notify_owner_side``).
        already = threads._who_can_open(kind, obj, threads._owner_side_emails(kind, obj))
    elif _from_added_person(kind, obj, message):
        owner_side = threads._who_can_open(kind, obj, threads._owner_side_emails(kind, obj))
        if message.author is not None:
            owner_side.discard(message.author.email)
        threads._send(kind, obj, owner_side, event="message")
        already = owner_side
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
        if _bouncing(code):
            _record_outside(message, code, ThreadDeliveryOutcome.BOUNCING)
            continue
        subject, body = outside_email(kind, obj, message, code, rows=rows)
        _send_outside(kind, obj, message, code, subject, body)
        sent += 1
    return sent


def _bouncing(code: ThreadOutsideCode) -> bool:
    """The address hard-bounced (or the relay stopped sending to it) since
    the code was issued (review F6; comms.bounces' blocking kinds)."""
    from comms.models import BLOCKING_BOUNCES, EmailBounce

    with system_access("outside address bounces"):
        return EmailBounce.objects.filter(
            address_hash=code.address_hash,
            kind__in=BLOCKING_BOUNCES,
            received_at__gte=code.issued_at,
        ).exists()


def _record_outside(message, code, outcome) -> None:
    with system_access("thread delivery"):
        ThreadDelivery.objects.create(
            message=message,
            outside_code=code,
            how=ThreadDeliveryHow.EMAIL_TEXT,
            outcome=outcome,
        )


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


def _send_outside(kind, obj, message, code, subject, body):
    """One plain email to one outside address, after the transaction
    commits, with its own reply code as Reply-To and a List-Unsubscribe
    that asks to stop; then a ``ThreadDelivery`` with what became of it
    (review F12)."""
    from comms import inbox

    address, reply = code.address, outside_reply_address(code)
    about = (inbox.thread_about(kind), obj.pk)
    stop = stop_link(code)

    def go():
        from django.core.mail import EmailMessage

        from comms import testmail
        from core.email import mail_about

        headers = {"List-Unsubscribe": f"<{stop}>"} if stop else None
        try:
            with mail_about(*about):
                count = EmailMessage(
                    subject,
                    body,
                    None,
                    [address],
                    reply_to=[reply] if reply else None,
                    headers=headers,
                ).send(fail_silently=False)
        except Exception as exc:  # the message is on the thread; only this email failed
            logger.warning("thread.outside_send_failed", extra={"exc_type": type(exc).__name__})
            count = 0
        if not count:
            outcome = ThreadDeliveryOutcome.FAILED
        elif testmail.active():
            outcome = ThreadDeliveryOutcome.REDIRECTED
        else:
            outcome = ThreadDeliveryOutcome.SENT
        _record_outside(message, code, outcome)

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
    if asks_to_stop(parsed):
        out.stop = True  # filed, never on the thread; the code is revoked on store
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


def asks_to_stop(parsed) -> bool:
    """The subject (after "Re:") or the first line of the text is just STOP
    or UNSUBSCRIBE."""
    subject = (parsed.subject or "").strip().lower()
    while subject[:3] in ("re:", "aw:") or subject[:4] == "fwd:":
        subject = subject.split(":", 1)[1].strip()
    first = ((parsed.text or "").strip().splitlines() or [""])[0].strip().lower().rstrip(".!")
    return subject in STOP_WORDS or first in STOP_WORDS


def stop_code(code: ThreadOutsideCode, email=None) -> bool:
    """The outside address asked to stop (a checked email from it to its own
    code): the code is revoked, nothing more is sent. Audited, ids only."""
    with transaction.atomic(), system_access("outside code stop"):
        if ThreadOutsideCodeRevoke.objects.filter(outside_code=code).exists():
            return False
        for each in _open_codes(code):
            ThreadOutsideCodeRevoke.objects.create(outside_code=each, why=RevokeWhy.STOP)
    from audit.models import Channel

    record_event(
        "thread.outside_stopped",
        actor=None,
        channel=Channel.WORKER,
        metadata={
            "kind": code.subject_kind,
            "object_id": code.subject_id,
            "code_id": code.pk,
            "email_id": getattr(email, "pk", None) or 0,
        },
    )
    return True


# --- Discard as spam or phishing (owner 2026-12-04, review F5) -------------------------------


def may_discard(kind: str, obj, message, user) -> bool:
    """A public message from an outside address or an added person, not yet
    discarded, by someone who may add people to this thread."""
    if message.internal or not policy.can(user, "thread.discard"):
        return False
    if not may_manage(kind, obj, user):
        return False
    if getattr(message, "_discard", None) is not None:
        return False
    return _from_added_person(kind, obj, message)


def discard(kind: str, obj, message_id: int, *, why: str, block: bool = False, actor, request=None):
    """Hide a message from everyone off the board side (an append-only
    discard record; the message itself is kept), revoke its sender's
    outside code and, when asked, block the sender in the inbox under the
    inbox's own rules (``inbox.junk``; a known person's address is never
    blocked). Returns (discard, block_error)."""
    from comms import inbox
    from comms.models import ThreadMessage

    policy.require(actor, "thread.discard", request=request)
    if why not in DiscardWhy.values:
        raise _error("Choose spam or phishing.")
    with system_access("thread discard"):
        message = (
            ThreadMessage.objects.filter(
                pk=message_id, subject_kind=kind, subject_id=obj.pk, internal=False
            )
            .select_related("outside_code", "inbound_email", "author")
            .first()
        )
        if message is None:
            raise Http404
        message._discard = ThreadMessageDiscard.objects.filter(message=message).first()
    if not may_discard(kind, obj, message, actor):
        raise _error("This message cannot be discarded here.")
    block_error = ""
    blocked = False
    if block:
        address = ""
        if message.inbound_email_id:
            address = message.inbound_email.sender_address
        elif message.outside_code_id:
            address = message.outside_code.address
        if not address:
            block_error = "This message did not come by email, so there is no sender to block."
        elif not policy.can(actor, "inbox.junk"):
            block_error = "Blocking a sender is for the board and the manager."
        else:
            try:
                inbox.block_sender(address, actor, request=request)
                blocked = True
            except inbox.InboxError as exc:
                block_error = str(exc)
    with transaction.atomic(), system_access("thread discard"):
        row = ThreadMessageDiscard.objects.create(
            message=message, why=why, blocked=blocked, by=actor
        )
        if message.outside_code_id:
            for each in _open_codes(message.outside_code):
                ThreadOutsideCodeRevoke.objects.create(
                    outside_code=each, revoked_by=actor, why=RevokeWhy.DISCARD
                )
    record_event(
        "thread.message_discarded",
        actor=actor,
        request=request,
        target=obj,
        metadata={
            "kind": kind,
            "object_id": obj.pk,
            "message_id": message.pk,
            "why": why,
            "blocked": blocked,
            "outside": bool(message.outside_code_id),
        },
    )
    return row, block_error


def discards(kind: str, subject_id: int) -> dict:
    """message id -> its discard record, for one thread."""
    with system_access("thread discards"):
        return {
            d.message_id: d
            for d in ThreadMessageDiscard.objects.filter(
                message__subject_kind=kind, message__subject_id=subject_id
            ).select_related("by")
        }


# --- The board side's view of who is on the thread -------------------------------------------


def panel(kind: str, obj, user) -> dict:
    """What the thread's "People in this conversation" box shows."""
    from comms import thread_anonymity

    manage = may_manage(kind, obj, user)
    board_side = False
    from comms import threads

    if kind in RECIPIENT_KINDS:
        board_side = threads.access(kind, obj, user).read_internal
    codes, codes_off = _split_codes(kind, obj.pk) if kind in RECIPIENT_KINDS else ([], [])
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
        out["participants"], people_off = _split_participants(kind, obj.pk)
        # Added while the home had earlier owners: off the conversation since.
        out["earlier_owners"] = len(people_off) + len(codes_off)
        out["codes"] = [(c, board_side_outside_label(c)) for c in codes]
    elif kind in RECIPIENT_KINDS:
        out["added"] = added_notes(kind, obj, user, codes=codes)
    if manage:
        from community.models import Person

        on_thread = {p.person_id for p in out.get("participants", [])}
        out["choices"] = [
            p
            for p in Person.objects.for_user(user).order_by("display_name", "pk")[:500]
            if p.pk not in on_thread
        ]
    return out


def added_notes(kind: str, obj, viewer, *, codes=None, rows=None) -> list[str]:
    """What the owner side and participants are told about who was added
    (owner 2026-12-04, review F4): "<name or 'Someone outside the portal'>
    was added to this conversation", oldest first; Anonymous mode turns
    homeowners into "Another Homeowner" and outside people into "Someone
    outside the portal". Never an address."""
    from comms import thread_anonymity

    rows = rows or thread_anonymity.rows_for(kind, obj.pk)
    codes = outside_codes(kind, obj.pk) if codes is None else codes

    def hidden(at) -> bool:
        # Switching Anonymous mode off reveals nothing already said
        # (D-MULTI-REPLY): someone added while it was on stays anonymous, or
        # the note would name the writer of the anonymous messages (Aikido #54).
        return rows.on or rows.on_at(at)

    entries = []
    for row in participants(kind, obj.pk):
        if row.person.user_id and row.person.user_id == getattr(viewer, "pk", None):
            label = "You were"
        else:
            name = thread_anonymity.ANON_LABEL if hidden(row.added_at) else _person_name(row.person)
            label = f"{name or 'A homeowner'} was"
        entries.append((row.added_at, label))
    for code in codes:
        hide = hidden(code.issued_at)
        if code.person_id:
            name = thread_anonymity.ANON_LABEL if hide else _person_name(code.person)
        else:
            name = OUTSIDE_LABEL if hide else code.name
        entries.append((code.issued_at, f"{name or OUTSIDE_LABEL} was"))
    entries.sort(key=lambda e: e[0])
    return [f"{label} added to this conversation." for _at, label in entries]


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
