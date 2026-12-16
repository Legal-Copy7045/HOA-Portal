"""Inbox speed (0.74.0, owner 2026-12-04: "what else would make the inbox
feature more efficient?"; all eight suggestions chosen).

1. One-click suggested item: ``suggestion`` (one known person with exactly
   one open item, an item the subject clearly names, or a filing rule's item)
   is offered as a single "Add to <item>" button that posts to the usual
   "Add to an item" step, so every rule of ``add_to_thread`` still applies.
2. Filing rules: ``InboxFilingRule`` (board, ``inbox.configure``): sender
   address, domain or subject words suggest or tick a tag in advance and
   suggest an item. A rule never files anything by itself.
3. Saved replies: ``InboxSavedReply`` (board): put into a thread's message
   box with the person's name and home filled in; a person edits and sends it.
4. "Jane is handling this": ``claim`` / ``take_over`` (a note) / ``release``
   on an email and the rest of its waiting conversation (board, manager).
5. Conversations: ``group`` joins emails by Message-ID, In-Reply-To and
   References, then by subject and sender for mail without those headers.
6. Snooze and follow-up: ``snooze`` hides a waiting email until a date (it
   comes back for everyone, and in My items for the person who snoozed it);
   ``follow_up`` is a My items reminder on a date for the person who set it.
7. Age colors: ``age`` against ``records.response_days``; text always comes
   with the color.
8. The daily Inbox email to board members: ``send_daily`` (counts and the
   oldest waiting emails by number and age only; no subject, sender or text).

Every action is an append-only ``InboxAction`` (state left as it is) plus an
audit event carrying ids, counts and dates only. Nobody claims, snoozes or
sets a reminder on an email from their own household (``core.conflicts``).
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.http import Http404
from django.utils import timezone

from audit.services import record_event
from comms import inbox_audit  # noqa: F401 (registers the audit actions)
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxDigestChoice,
    InboxFilingRule,
    InboxRuleMatch,
    InboxSavedReply,
    InboxState,
    InboxTag,
)
from core import policy
from core.scoping import system_access

NOTE_MAX = 300
SNOOZE_MAX_DAYS = 365
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ANGLE = re.compile(r"[<>]")


class SpeedError(ValueError):
    """A refused step; the message is safe to show."""


def _today() -> datetime.date:
    return timezone.localdate()


def clean_note(note: str, *, required: bool = False) -> str:
    note = " ".join(_CONTROL.sub(" ", note or "").split())
    if required and len(note) < 3:
        raise SpeedError("Add a short note saying why.")
    if len(note) > NOTE_MAX:
        raise SpeedError(f"Keep the note to {NOTE_MAX} characters.")
    return note


def _not_junk(email: InboundEmail) -> None:
    from comms.inbox import current_state

    if current_state(email) == InboxState.JUNK_DELETED:
        raise SpeedError("That email was deleted as junk.")


def own_household(actor, email: InboundEmail) -> bool:
    """The email is from the actor or someone sharing their home (D65): they
    do not handle it with staff powers."""
    from comms import inbox_ui
    from core import conflicts

    own = policy.roles_for(actor).person_id
    for person in inbox_ui.people_of(email):
        if person.pk == own or conflicts.shares_a_home(actor, person):
            return True
    return False


def _refuse_own(actor, email: InboundEmail, action: str, request=None) -> None:
    if own_household(actor, email):
        from comms import inbox_ui
        from core import conflicts

        people = inbox_ui.people_of(email)
        conflicts.audit_refusal(actor, people[0], area="Inbox", action=action, request=request)
        raise SpeedError("This email is from your own household: another board member handles it.")


# --- 7. Age -----------------------------------------------------------------------------------


def response_days() -> int | None:
    """The board's response time (``records.response_days``), or None."""
    from community.rules import rule

    try:
        days = rule("records.response_days")
    except (KeyError, ValueError, TypeError):
        return None
    try:
        days = int(days) if days is not None else None
    except (TypeError, ValueError):
        return None
    return days if days and days > 0 else None


@dataclass(frozen=True)
class Age:
    days: int
    tone: str  # neutral, warning, danger
    text: str
    level: str  # new, soon, late (for tests and the digest)


def age(since: datetime.datetime, days_allowed: int | None, today=None) -> Age:
    """How long an email has waited, by the portal's own clock (``imported_at``,
    never the sender's Date header). Past the response time: danger; past half
    of it: warning. Text always says the same as the color."""
    today = today or _today()
    waited = max(0, (today - timezone.localtime(since).date()).days)
    when = "New today" if waited == 0 else f"Waiting {waited} day{'s' if waited != 1 else ''}"
    if days_allowed and waited >= days_allowed:
        return Age(waited, "danger", f"{when}: past the {days_allowed}-day response time", "late")
    if days_allowed and waited * 2 >= days_allowed:
        return Age(waited, "warning", f"{when}: answer soon", "soon")
    return Age(waited, "neutral", when, "new")


# --- 5. Conversations -------------------------------------------------------------------------

_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv|antw)\s*(\[\d+\])?\s*:\s*)+", re.IGNORECASE)


def subject_key(subject: str) -> str:
    """The subject without Re:/Fwd: prefixes, lower case, single spaces."""
    s = _PREFIX.sub("", subject or "")
    return " ".join(s.split()).lower()[:200]


def _ids(text: str) -> list[str]:
    return [t.strip("<>").lower() for t in (text or "").split() if t.strip("<>")]


@dataclass
class Group:
    ids: list[int]  # newest first
    newest: int
    oldest_at: datetime.datetime
    newest_at: datetime.datetime
    emails: list = field(default_factory=list)
    # Any email in the row the mail server could not check (Aikido #50): the
    # row says "Not checked" whatever its newest email is.
    unchecked: bool = False

    @property
    def count(self) -> int:
        return len(self.ids)

    @property
    def value(self) -> str:
        return ",".join(str(i) for i in self.ids)


GROUP_ROWS_MAX = 5000  # the rows a list groups at once (a 44-home community has far fewer)
LIGHT = (
    "pk",
    "message_id",
    "in_reply_to",
    "subject",
    "sender_hash",
    "imported_at",
    "received_at",
    "auth",
)


def group(rows) -> list[Group]:
    """Join ``rows`` (dicts or tuples of ``LIGHT``) into conversations of one
    sender each: by Message-ID, In-Reply-To and References first; an email
    without those headers joins the same sender's mail with the same subject
    (Re:/Fwd: removed). Each group lists its emails newest first."""
    rows = [r if isinstance(r, dict) else dict(zip(LIGHT, r, strict=True)) for r in rows]
    parent = {r["pk"]: r["pk"] for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    # Owner 2026-12-04 (review S1): one row holds one sender's emails only, so
    # a neighbor's Reply all (or a forged References id) never joins another
    # person's row, claim or bulk File. Aikido #50: nor does mail the server
    # could not check join a checked row (a forged From with the resident's
    # subject or message id would otherwise be filed with their real mail).
    by_ref: dict[tuple, int] = {}
    by_subject: dict[tuple, list[dict]] = {}
    for r in rows:
        checked = r.get("auth") == "checked"
        for ref in _ids(r["message_id"]) + _ids(r["in_reply_to"]):
            key = (ref, r["sender_hash"], checked)
            if key in by_ref:
                union(r["pk"], by_ref[key])
            else:
                by_ref[key] = r["pk"]
        key = (subject_key(r["subject"]), r["sender_hash"], checked)
        if key[0] and key[1]:
            by_subject.setdefault(key, []).append(r)
    # The fallback: an email without those headers (a reply written as a new
    # message) joins the others from the same sender with the same subject.
    for members in by_subject.values():
        bare = [m for m in members if not _ids(m["in_reply_to"])]
        if not bare or len(members) < 2:
            continue
        for m in members:
            union(m["pk"], bare[0]["pk"])
    groups: dict[int, list[dict]] = {}
    for r in rows:
        groups.setdefault(find(r["pk"]), []).append(r)
    out = []
    for members in groups.values():
        members.sort(key=lambda m: (m["received_at"], m["pk"]), reverse=True)
        out.append(
            Group(
                ids=[m["pk"] for m in members],
                newest=members[0]["pk"],
                oldest_at=min(m["imported_at"] for m in members),
                newest_at=members[0]["received_at"],
                unchecked=any(m.get("auth") == "not_checked" for m in members),
            )
        )
    return out


def sort_groups(groups: list[Group], order: str) -> list[Group]:
    if order == "oldest":
        return sorted(groups, key=lambda g: (g.oldest_at, g.newest))
    return sorted(groups, key=lambda g: (g.newest_at, g.newest), reverse=True)


def conversation_of(email: InboundEmail, user, *, same_sender: bool = False) -> list[InboundEmail]:
    """The other emails ``user`` may see in ``email``'s conversation (the
    email itself left out), newest first. Others' replies are listed on the
    email page ("same conversation"); ``same_sender`` keeps the sender's own
    (what a claim covers)."""
    from comms import inbox_ui

    rows = inbox_ui.visible_emails(user)
    key = subject_key(email.subject)
    refs = set(_ids(email.message_id) + _ids(email.in_reply_to))
    q = Q(sender_hash=email.sender_hash, subject__icontains=key) if key else Q(pk__in=[])
    for ref in list(refs)[:20]:
        # Stored as the parser stores them: without angle brackets (review B2).
        q |= Q(message_id__iexact=ref) | Q(in_reply_to__icontains=ref)
    candidates = list(rows.filter(q).values(*LIGHT)[:200])
    if not any(c["pk"] == email.pk for c in candidates):
        candidates.append({k: getattr(email, k) for k in LIGHT})
    # Linked by headers whoever sent them, for the page; one sender for claims.
    linked = _linked_ids(email, candidates)
    if same_sender:
        mine = {g_id for g in group(candidates) if email.pk in g.ids for g_id in g.ids}
        linked = [i for i in linked if i in mine]
    found = {e.pk: e for e in rows.filter(pk__in=linked)}
    others = sorted(found.values(), key=lambda e: (e.received_at, e.pk), reverse=True)
    return others


def _linked_ids(email, candidates) -> list[int]:
    """Ids of ``candidates`` joined to ``email`` through header ids (any
    sender) or, for mail without headers, the same sender and subject."""
    parent = {c["pk"]: c["pk"] for c in candidates}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_ref: dict[str, int] = {}
    for c in candidates:
        for ref in _ids(c["message_id"]) + _ids(c["in_reply_to"]):
            if ref in by_ref:
                parent[find(c["pk"])] = find(by_ref[ref])
            else:
                by_ref[ref] = c["pk"]
    for g in group(candidates):
        for other in g.ids[1:]:
            parent[find(other)] = find(g.ids[0])
    root = find(email.pk)
    return [c["pk"] for c in candidates if c["pk"] != email.pk and find(c["pk"]) == root]


# --- 4. Claims --------------------------------------------------------------------------------

CLAIM_KINDS = (InboxActionKind.CLAIM, InboxActionKind.TAKE_OVER, InboxActionKind.RELEASE)


def may_see_claims(user) -> bool:
    return policy.can(user, "inbox.claim")


def claims_for(email_ids) -> dict[int, InboxAction]:
    """The current holder's action per email (claim or take-over), leaving
    out emails nobody holds."""
    ids = list(email_ids)
    if not ids:
        return {}
    with system_access("inbox claims"):
        rows = (
            InboxAction.objects.filter(email_id__in=ids, kind__in=CLAIM_KINDS)
            .select_related("actor")
            .order_by("email_id", "-at", "-id")
        )
        out: dict[int, InboxAction] = {}
        seen: set[int] = set()
        for r in rows:
            if r.email_id in seen:
                continue
            seen.add(r.email_id)
            if r.kind != InboxActionKind.RELEASE:
                out[r.email_id] = r
    return out


def current_claim(email: InboundEmail) -> InboxAction | None:
    return claims_for([email.pk]).get(email.pk)


def holder_name(action: InboxAction | None, viewer=None) -> str:
    from core import delayed

    if action is None:
        return ""
    if viewer is not None and action.actor_id == viewer.pk:
        return "You"
    return delayed.name(action.actor)


def claim_annotation(queryset):
    """``_claim_kind`` and ``_claim_actor`` on InboundEmail rows (the newest
    claim-type action): one query for lists and counts."""
    newest = (
        InboxAction.objects.unscoped("inbox claim annotation")
        .filter(email=OuterRef("pk"), kind__in=CLAIM_KINDS)
        .order_by("-at", "-id")
    )
    return queryset.annotate(
        _claim_kind=Subquery(newest.values("kind")[:1]),
        _claim_actor=Subquery(newest.values("actor_id")[:1]),
    )


def _waiting_in_conversation(email: InboundEmail, actor) -> list[InboundEmail]:
    from comms.inbox import current_state

    return [
        e
        for e in conversation_of(email, actor, same_sender=True)
        if current_state(e) == InboxState.INBOX
    ]


def claim(email: InboundEmail, actor, *, note: str = "", request=None) -> list[InboxAction]:
    """ "I'm handling this": the email and the rest of its waiting conversation.
    Held by someone else: a take-over, which needs a note and tells them."""
    policy.require(actor, "inbox.claim")
    _not_junk(email)
    _refuse_own(actor, email, "claim", request)
    current = current_claim(email)
    if current is not None and current.actor_id == actor.pk:
        raise SpeedError("You're already handling this.")
    taking = current is not None
    note = clean_note(note, required=taking)
    targets = [email] + [
        e for e in _waiting_in_conversation(email, actor) if not own_household(actor, e)
    ]
    held = claims_for([e.pk for e in targets])
    out = []
    told: set[int] = set()
    with transaction.atomic():
        for e in targets:
            prev = held.get(e.pk)
            if prev is not None and prev.actor_id == actor.pk:
                continue
            if prev is not None and e.pk != email.pk and not taking:
                continue  # another person's email in the conversation: left alone
            action = InboxAction.objects.create(
                email=e,
                kind=InboxActionKind.TAKE_OVER if prev is not None else InboxActionKind.CLAIM,
                actor=actor,
                answers=prev,
                note=note if prev is not None or e.pk == email.pk else "",
            )
            out.append(action)
            if prev is not None and prev.actor_id:
                told.add(prev.actor_id)
        record_event(
            "inbox.taken_over" if taking else "inbox.claimed",
            actor=actor,
            request=request,
            metadata={
                "email_id": email.pk,
                "count": len(out),
                "from_user_ids": ",".join(str(i) for i in sorted(told)),
            },
        )
        if told:
            _tell_taken_over(email, actor, told)
    return out


def _tell_taken_over(email: InboundEmail, actor, user_ids: set[int]) -> None:
    """The person who was handling it is told who took over (no text)."""
    from django.contrib.auth import get_user_model
    from django.urls import reverse

    from comms.notify import send_now
    from core import delayed

    emails = set(
        get_user_model()
        .objects.filter(pk__in=user_ids, is_active=True)
        .values_list("email", flat=True)
    )
    link = _absolute(reverse("inbox_email", args=[email.pk]))
    send_now(
        emails,
        subject="Someone took over an Inbox email you were handling",
        body=(
            f"{delayed.name(actor)} has taken over Inbox email #{email.pk} from you and left "
            "a note. "
            f"You can read it on the email's page (sign in first):\n{link}"
        ),
        board=True,
        area="Inbox",
    )


def _absolute(path: str) -> str:
    """A link an email can carry: the portal's own address first (review B1)."""
    from django.conf import settings

    return getattr(settings, "PORTAL_BASE_URL", "").rstrip("/") + path


def release(email: InboundEmail, actor, *, request=None) -> list[InboxAction]:
    """Stop handling it: the email and the rest of its conversation the
    actor holds."""
    policy.require(actor, "inbox.claim")
    current = current_claim(email)
    if current is None or current.actor_id != actor.pk:
        raise SpeedError("You aren't handling this email.")
    targets = [email, *_waiting_in_conversation(email, actor)]
    held = claims_for([e.pk for e in targets])
    out = []
    with transaction.atomic():
        for e in targets:
            prev = held.get(e.pk)
            if prev is None or prev.actor_id != actor.pk:
                continue
            out.append(
                InboxAction.objects.create(
                    email=e, kind=InboxActionKind.RELEASE, actor=actor, answers=prev
                )
            )
        record_event(
            "inbox.released",
            actor=actor,
            request=request,
            metadata={"email_id": email.pk, "count": len(out)},
        )
    return out


def claim_counts(queryset, user) -> dict:
    """``{"mine", "others", "nobody"}`` among ``queryset`` (one query)."""
    from django.db.models import Count

    rows = claim_annotation(queryset)
    held = Q(_claim_kind__in=[InboxActionKind.CLAIM, InboxActionKind.TAKE_OVER])
    agg = rows.aggregate(
        mine=Count("pk", filter=held & Q(_claim_actor=user.pk)),
        held=Count("pk", filter=held),
        total=Count("pk"),
    )
    return {
        "mine": agg["mine"],
        "others": agg["held"] - agg["mine"],
        "nobody": agg["total"] - agg["held"],
    }


def conversation_counts(queryset, user, *, with_claims: bool) -> dict:
    """D179 (owner 2026-12-08): the waiting count is conversations, each
    once (``group``), never emails. ``{"total", "mine", "others", "nobody"}``;
    a conversation is someone's when any of its emails is held. Reads at most
    ``GROUP_ROWS_MAX`` rows (two queries)."""
    light = list(queryset.values(*LIGHT)[:GROUP_ROWS_MAX])
    groups = group(light)
    out = {"total": len(groups), "mine": 0, "others": 0, "nobody": 0}
    if not with_claims:
        return out
    claims = claims_for([r["pk"] for r in light])
    for g in groups:
        holder = next((claims[i] for i in g.ids if i in claims), None)
        if holder is None:
            out["nobody"] += 1
        elif holder.actor_id == user.pk:
            out["mine"] += 1
        else:
            out["others"] += 1
    return out


# --- 6. Snooze and follow-up ------------------------------------------------------------------

SNOOZE_KINDS = (InboxActionKind.SNOOZE, InboxActionKind.SNOOZE_END)


def _date(value) -> datetime.date:
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(str(value or "").strip())
    except ValueError as exc:
        raise SpeedError("Choose a date.") from exc


def _future(value) -> datetime.date:
    day = _date(value)
    today = _today()
    if day <= today:
        raise SpeedError("Choose a date after today.")
    if day > today + datetime.timedelta(days=SNOOZE_MAX_DAYS):
        raise SpeedError("Choose a date within a year.")
    return day


def snooze_annotation(queryset):
    newest = (
        InboxAction.objects.unscoped("inbox snooze annotation")
        .filter(email=OuterRef("pk"), kind__in=SNOOZE_KINDS)
        .order_by("-at", "-id")
    )
    return queryset.annotate(
        _snooze_kind=Subquery(newest.values("kind")[:1]),
        _snooze_until=Subquery(newest.values("until")[:1]),
    )


def _snoozed_q(today) -> Q:
    return Q(_snooze_kind=InboxActionKind.SNOOZE, _snooze_until__gt=today)


def without_snoozed(queryset, today=None):
    """Rows not snoozed past today (a snooze ends on its date)."""
    today = today or _today()
    # Spelled out: an exclude() on an annotation that is NULL (never snoozed)
    # would drop the row too.
    return snooze_annotation(queryset).filter(
        Q(_snooze_kind__isnull=True)
        | Q(_snooze_kind=InboxActionKind.SNOOZE_END)
        | Q(_snooze_until__isnull=True)
        | Q(_snooze_until__lte=today)
    )


def only_snoozed(queryset, today=None):
    return snooze_annotation(queryset).filter(_snoozed_q(today or _today()))


def current_snooze(email: InboundEmail) -> InboxAction | None:
    """The snooze in force on ``email`` (its date not reached), else None."""
    with system_access("inbox snooze"):
        newest = (
            InboxAction.objects.filter(email=email, kind__in=SNOOZE_KINDS)
            .select_related("actor")
            .order_by("-at", "-id")
            .first()
        )
    if newest is None or newest.kind != InboxActionKind.SNOOZE:
        return None
    return newest if newest.until and newest.until > _today() else None


def returned_snooze(email: InboundEmail, user) -> InboxAction | None:
    """``user``'s snooze that already came back and still shows in their My
    items (its date reached, not ended since), else None."""
    with system_access("inbox snooze"):
        newest = (
            InboxAction.objects.filter(email=email, kind__in=SNOOZE_KINDS)
            .order_by("-at", "-id")
            .first()
        )
    if (
        newest is not None
        and newest.kind == InboxActionKind.SNOOZE
        and newest.actor_id == user.pk
        and newest.until
        and newest.until <= _today()
    ):
        return newest
    return None


def snooze(email: InboundEmail, actor, until, *, note: str = "", request=None) -> InboxAction:
    """Hide a waiting email until ``until``: it comes back to the waiting
    list for everyone on that date, and to My items for ``actor``."""
    from comms.inbox import current_state

    policy.require(actor, "inbox.snooze")
    if current_state(email) != InboxState.INBOX:
        raise SpeedError("Only an email waiting in the Inbox can be snoozed.")
    _refuse_own(actor, email, "snooze", request)
    day = _future(until)
    note = clean_note(note)
    with transaction.atomic():
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.SNOOZE, actor=actor, until=day, note=note
        )
        record_event(
            "inbox.snoozed",
            actor=actor,
            request=request,
            metadata={"email_id": email.pk, "until": day.isoformat()},
        )
    return action


def end_snooze(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """Back now (the snoozer or a board member), or "Done" on the My items
    reminder of a snooze that already came back (its setter only); never on
    the actor's own household (review B7)."""
    policy.require(actor, "inbox.snooze")
    _refuse_own(actor, email, "snooze_end", request)
    with system_access("inbox snooze"):
        newest = (
            InboxAction.objects.filter(email=email, kind__in=SNOOZE_KINDS)
            .order_by("-at", "-id")
            .first()
        )
    if newest is None or newest.kind != InboxActionKind.SNOOZE:
        raise SpeedError("That email isn't snoozed.")
    mine = newest.actor_id == actor.pk
    came_back = newest.until is not None and newest.until <= _today()
    if not mine and (came_back or not policy.roles_for(actor).has(policy.BOARD)):
        raise SpeedError("Only the person who snoozed it, or a board member, can end the snooze.")
    with transaction.atomic():
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.SNOOZE_END, actor=actor, answers=newest
        )
        record_event(
            "inbox.snooze_ended",
            actor=actor,
            request=request,
            metadata={"email_id": email.pk},
        )
    return action


def follow_up(email: InboundEmail, actor, until, *, note: str = "", request=None) -> InboxAction:
    """A reminder in ``actor``'s My items on ``until`` (the email stays where
    it is). Any email they can see, junk deletes excepted."""
    policy.require(actor, "inbox.follow_up")
    _not_junk(email)
    _refuse_own(actor, email, "follow_up", request)
    day = _future(until)
    note = clean_note(note)
    with transaction.atomic():
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.FOLLOW_UP, actor=actor, until=day, note=note
        )
        record_event(
            "inbox.follow_up_set",
            actor=actor,
            request=request,
            metadata={"email_id": email.pk, "until": day.isoformat()},
        )
    return action


def open_follow_ups(email: InboundEmail, user) -> list[InboxAction]:
    """``user``'s own reminders on ``email`` not marked done."""
    with system_access("inbox follow-ups"):
        done = InboxAction.objects.filter(
            kind=InboxActionKind.FOLLOW_UP_DONE, answers=OuterRef("pk")
        )
        from django.db.models import Exists

        return list(
            InboxAction.objects.filter(email=email, kind=InboxActionKind.FOLLOW_UP, actor=user)
            .exclude(Exists(done))
            .order_by("until", "id")
        )


def follow_up_done(reminder: InboxAction, actor, *, request=None) -> InboxAction:
    policy.require(actor, "inbox.follow_up")
    if reminder.kind != InboxActionKind.FOLLOW_UP or reminder.actor_id != actor.pk:
        raise SpeedError("That isn't one of your reminders.")
    with system_access("inbox follow-ups"):
        if InboxAction.objects.filter(
            kind=InboxActionKind.FOLLOW_UP_DONE, answers=reminder
        ).exists():
            raise SpeedError("That reminder is already done.")
    with transaction.atomic():
        action = InboxAction.objects.create(
            email=reminder.email,
            kind=InboxActionKind.FOLLOW_UP_DONE,
            actor=actor,
            answers=reminder,
        )
        record_event(
            "inbox.follow_up_done",
            actor=actor,
            request=request,
            metadata={"email_id": reminder.email_id, "action_id": reminder.pk},
        )
    return action


def my_items(user, today=None) -> list:
    """My items for ``user``: their snoozed emails that came back and still
    wait, and their follow-up reminders that are due (the email still
    visible to them)."""
    from django.db.models import Exists
    from django.urls import reverse

    from comms import inbox_ui
    from comms.inbox import feature_on, in_state
    from core.my_items import Item

    if not policy.can(user, "inbox.view") or not feature_on():
        return []  # nothing of the Inbox shows with the feature off (review B6)
    today = today or _today()
    visible = inbox_ui.visible_emails(user)
    out = []
    with system_access("inbox my items"):
        newest_snooze = (
            InboxAction.objects.filter(email=OuterRef("email"), kind__in=SNOOZE_KINDS)
            .order_by("-at", "-id")
            .values("pk")[:1]
        )
        done = InboxAction.objects.filter(
            kind=InboxActionKind.FOLLOW_UP_DONE, answers=OuterRef("pk")
        )
        # One query for both kinds (the query budget of every board page).
        rows = list(
            InboxAction.objects.filter(
                kind__in=[InboxActionKind.SNOOZE, InboxActionKind.FOLLOW_UP],
                actor=user,
                until__lte=today,
            )
            .annotate(_newest=Subquery(newest_snooze), _done=Exists(done))
            .filter(
                Q(kind=InboxActionKind.SNOOZE, pk=F("_newest"))
                | Q(kind=InboxActionKind.FOLLOW_UP, _done=False)
            )
            .values_list("kind", "pk", "email_id", "until", "note")
        )
    snoozes = [(e, u) for k, _pk, e, u, _n in rows if k == InboxActionKind.SNOOZE]
    reminders = [(pk, e, u, n) for k, pk, e, u, n in rows if k == InboxActionKind.FOLLOW_UP]
    waiting = set(
        in_state(visible.filter(pk__in=[e for e, _ in snoozes]), InboxState.INBOX).values_list(
            "pk", flat=True
        )
    )
    shown = {e.pk: e for e in visible.filter(pk__in=[r[1] for r in reminders] + list(waiting))}
    for email_id, until in snoozes:
        email = shown.get(email_id)
        if email is None or email_id not in waiting:
            continue
        out.append(
            Item(
                area="Inbox",
                title="A snoozed email is back",
                detail=f"{(email.subject or '(no subject)')[:80]} · snoozed until {until:%b %-d}",
                url=reverse("inbox_email", args=[email_id]),
                tone="info",
                due=until,
            )
        )
    for _pk, email_id, until, note in reminders:
        email = shown.get(email_id)
        if email is None:
            continue
        detail = (email.subject or "(no subject)")[:80]
        if note:
            detail += f" · {note[:80]}"
        out.append(
            Item(
                area="Inbox",
                title="Follow up on an email",
                detail=detail,
                url=reverse("inbox_email", args=[email_id]),
                tone="warning" if until < today else "info",
                due=until,
            )
        )
    return out


# --- 2. Filing rules --------------------------------------------------------------------------

RULE_NAME_MAX = 80
RULE_VALUE_MAX = 200
RULES_MAX = 100
SUBJECT_WORDS_MAX = 8


def clean_rule_value(match: str, value: str) -> str:
    value = " ".join(_CONTROL.sub(" ", value or "").split()).lower()
    if not value:
        raise SpeedError("Say what the rule looks for.")
    if len(value) > RULE_VALUE_MAX or _ANGLE.search(value):
        raise SpeedError(f"Keep it to {RULE_VALUE_MAX} plain characters (no < or >).")
    if match == InboxRuleMatch.SENDER:
        if " " in value or value.count("@") != 1 or value.startswith("@") or value.endswith("@"):
            raise SpeedError("Give one whole address, like billing@pool.example.")
    elif match == InboxRuleMatch.DOMAIN:
        value = value.lstrip("@")
        if " " in value or "@" in value or "." not in value.strip("."):
            raise SpeedError("Give a domain, like pool.example.")
    elif match == InboxRuleMatch.SUBJECT:
        if len(value.split()) > SUBJECT_WORDS_MAX:
            raise SpeedError(f"Use at most {SUBJECT_WORDS_MAX} words.")
    else:
        raise SpeedError("Choose what the rule looks at.")
    return value


def create_rule(
    actor,
    *,
    name: str,
    match: str,
    value: str,
    tag_id=None,
    precheck: bool = True,
    item: str = "",
    request=None,
) -> InboxFilingRule:
    """A new filing rule (board). It suggests; it never files."""
    from comms import inbox_filing

    policy.require(actor, "inbox.configure")
    name = " ".join(_CONTROL.sub(" ", name or "").split())
    if not name or len(name) > RULE_NAME_MAX or _ANGLE.search(name):
        raise SpeedError(f"Give the rule a plain name of up to {RULE_NAME_MAX} characters.")
    value = clean_rule_value(match, value)
    tag = None
    if tag_id:
        try:
            tag = InboxTag.objects.filter(active=True, pk=int(tag_id)).first()
        except (TypeError, ValueError):
            tag = None
        if tag is None:
            raise SpeedError("Choose an active tag.")
    kind, pk = "", None
    if (item or "").strip():
        try:
            kind, pk = inbox_filing.parse_choice(item.strip())
            if kind not in inbox_filing.THREAD_KINDS:
                raise inbox_filing.FilingError(
                    "not a thread kind"  # us-english: keep (code error, never suggested)
                )
            inbox_filing.item_for(kind, pk, actor)
        except (Http404, inbox_filing.FilingError) as exc:  # a bad value, or out of scope
            raise SpeedError(
                "That item was not found: use request, arc, violation or work_order and its "
                "number, like request:12."
            ) from exc
    if tag is None and not kind:
        raise SpeedError("A rule suggests a tag, an item or both.")
    if InboxFilingRule.objects.filter(active=True).count() >= RULES_MAX:
        raise SpeedError(f"At most {RULES_MAX} rules are on at once: switch one off first.")
    with transaction.atomic():
        rule_obj = InboxFilingRule.objects.create(
            name=name,
            match=match,
            value=value,
            tag=tag,
            precheck=bool(precheck) and tag is not None,
            item_kind=kind,
            item_id=pk,
            created_by=actor,
        )
        record_event(
            "inbox.rule_created", actor=actor, request=request, metadata={"rule_id": rule_obj.pk}
        )
    return rule_obj


def set_rule_active(rule_obj: InboxFilingRule, *, active: bool, actor, request=None):
    policy.require(actor, "inbox.configure")
    if rule_obj.active == active:
        return rule_obj
    rule_obj.active = active
    rule_obj.archived_by, rule_obj.archived_at = (None, None) if active else (actor, timezone.now())
    rule_obj.save(update_fields=["active", "archived_by", "archived_at"])
    record_event(
        "inbox.rule_on" if active else "inbox.rule_off",
        actor=actor,
        request=request,
        metadata={"rule_id": rule_obj.pk},
    )
    return rule_obj


def rule_matches(rule_obj: InboxFilingRule, email: InboundEmail) -> bool:
    sender = (email.sender_address or "").strip().lower()
    if rule_obj.match == InboxRuleMatch.SENDER:
        return bool(sender) and sender == rule_obj.value
    if rule_obj.match == InboxRuleMatch.DOMAIN:
        domain = sender.rpartition("@")[2]
        return bool(domain) and (domain == rule_obj.value or domain.endswith("." + rule_obj.value))
    if rule_obj.match == InboxRuleMatch.SUBJECT:
        words = set(re.findall(r"[\w'-]+", (email.subject or "").lower()))
        wanted = re.findall(r"[\w'-]+", rule_obj.value)
        return bool(wanted) and all(w in words for w in wanted)
    return False


def rules_for(email: InboundEmail) -> list[InboxFilingRule]:
    return [
        r
        for r in InboxFilingRule.objects.filter(active=True).select_related("tag")
        if rule_matches(r, email)
    ]


def rule_tags(rules) -> tuple[set[int], list[InboxTag]]:
    """(tag ids ticked in advance, tags only suggested) from matched rules."""
    ticked, suggested = set(), []
    for r in rules:
        if r.tag is None or not r.tag.active:
            continue
        if r.precheck:
            ticked.add(r.tag_id)
        elif r.tag not in suggested:
            suggested.append(r.tag)
    return ticked, [t for t in suggested if t.pk not in ticked]


# --- 1. The one-click suggested item ----------------------------------------------------------


@dataclass
class Suggestion:
    choice: object  # comms.inbox_filing.Choice
    why: str


def _clearly_named(choices, subject: str):
    subject_norm = subject_key(subject)
    if not subject_norm:
        return None
    hits = []
    for c in choices:
        title = " ".join((c.title or "").split()).lower()
        number = re.search(rf"(?<![\w]){re.escape(c.number)}(?!\d)", subject_norm)
        if number or (len(title) >= 6 and (title in subject_norm or subject_norm == title)):
            hits.append(c)
    return hits[0] if len(hits) == 1 else None


def suggestion(email: InboundEmail, actor, people, rules=()) -> Suggestion | None:
    """One item to offer as a single "Add to <item>" button, or None:
    one known person with exactly one open item; else the one open item of
    theirs the subject names; else a filing rule's item."""
    from comms import inbox_filing
    from comms.inbox import current_state

    if not policy.can(actor, "inbox.act") or current_state(email) != InboxState.INBOX:
        return None
    people = list({p.pk: p for p in people if p is not None}.values())
    if people:
        open_items = [c for c in inbox_filing.items_for_people(people, actor) if not c.closed]
        if len(people) == 1 and len(open_items) == 1:
            return Suggestion(open_items[0], f"{people[0].display_name} has one open item")
        named = _clearly_named(open_items, email.subject)
        if named is not None:
            return Suggestion(named, "The subject names this item")
    for r in rules:
        if not r.item_kind or not r.item_id:
            continue
        try:
            obj = inbox_filing.item_for(r.item_kind, r.item_id, actor)
        except Http404:  # out of scope, or gone
            obj = None
        if obj is None:
            continue
        if not inbox_filing.may_act_on(r.item_kind, obj, actor):
            continue
        choice = inbox_filing.describe(r.item_kind, [obj])[0]
        if choice.closed or r.item_kind not in inbox_filing.THREAD_KINDS:
            continue
        return Suggestion(choice, f"The board's rule “{r.name}”")
    return None


# --- 3. Saved replies -------------------------------------------------------------------------

REPLY_TITLE_MAX = 80
REPLY_BODY_MAX = 4000
PLACEHOLDERS = ("{name}", "{home}", "{board}")


def _clean_reply(title: str, body: str) -> tuple[str, str]:
    title = " ".join(_CONTROL.sub(" ", title or "").split())
    if not title or len(title) > REPLY_TITLE_MAX or _ANGLE.search(title):
        raise SpeedError(f"Give it a plain title of up to {REPLY_TITLE_MAX} characters.")
    body = _CONTROL.sub("", (body or "").replace("\r\n", "\n")).strip()
    if not body:
        raise SpeedError("Write the reply.")
    if len(body) > REPLY_BODY_MAX:
        raise SpeedError(f"Keep a saved reply to {REPLY_BODY_MAX} characters.")
    return title, body


def save_reply(actor, *, title: str, body: str, reply=None, request=None) -> InboxSavedReply:
    """Create a saved reply, or change one (board)."""
    from django.db import IntegrityError

    policy.require(actor, "inbox.configure")
    title, body = _clean_reply(title, body)
    key = title.lower()
    clash = InboxSavedReply.objects.filter(title_key=key)
    if reply is not None:
        clash = clash.exclude(pk=reply.pk)
    if clash.exists():
        raise SpeedError("A saved reply with that title already exists.")
    try:
        with transaction.atomic():
            if reply is None:
                reply = InboxSavedReply.objects.create(
                    title=title, title_key=key, body=body, created_by=actor
                )
                event = "inbox.saved_reply_created"
            else:
                reply.title, reply.title_key, reply.body = title, key, body
                reply.changed_by, reply.changed_at = actor, timezone.now()
                reply.save()
                event = "inbox.saved_reply_changed"
            record_event(event, actor=actor, request=request, metadata={"reply_id": reply.pk})
    except IntegrityError as exc:
        raise SpeedError("A saved reply with that title already exists.") from exc
    return reply


def set_reply_active(reply: InboxSavedReply, *, active: bool, actor, request=None):
    policy.require(actor, "inbox.configure")
    if reply.active == active:
        return reply
    reply.active = active
    reply.changed_by, reply.changed_at = actor, timezone.now()
    reply.save(update_fields=["active", "changed_by", "changed_at"])
    record_event(
        "inbox.saved_reply_unarchived" if active else "inbox.saved_reply_archived",
        actor=actor,
        request=request,
        metadata={"reply_id": reply.pk},
    )
    return reply


def fill(body: str, *, name: str, home: str, board: str) -> str:
    """The saved reply with its placeholders filled (plain replacement: no
    other brace or format code is read)."""
    values = {"name": name or "", "home": home or "", "board": board or ""}
    # One pass, so a name containing "{home}" is not filled again (review N1).
    return re.sub(r"\{(name|home|board)\}", lambda m: values[m.group(1)], body)


def thread_person_home(kind: str, obj) -> tuple[str, str]:
    """The owner side of a thread: the person's name and their home's
    address ("" when there is none, e.g. a work order)."""
    from community.models import Ownership, Person

    name, home = "", ""
    with system_access("saved reply fill"):
        lot = getattr(obj, "lot", None) if hasattr(obj, "lot_id") else None
        home = getattr(lot, "street_address", "") or ""
        person = None
        if kind == "request" and getattr(obj, "requested_by_id", None):
            person = Person.objects.filter(user_id=obj.requested_by_id).first()
        elif kind == "arc" and getattr(obj, "applicant_id", None):
            person = Person.objects.filter(pk=obj.applicant_id).first()
        elif kind == "violation" and getattr(obj, "lot_id", None):
            row = (
                Ownership.objects.active()
                .filter(lot_id=obj.lot_id)
                .select_related("person")
                .order_by("id")
                .first()
            )
            person = row.person if row else None
        if person is not None:
            name = person.display_name
    return name, home


def may_use_replies(user, request=None) -> bool:
    from core import features

    return policy.can(user, "inbox.saved_reply_use") and features.enabled("inbox", request)


def saved_reply_box(kind: str, obj, user, chosen_id, request=None) -> dict:
    """For a thread's message box (staff posting there): the active saved
    replies, and the chosen one's text filled in for the thread's person."""
    from comms.inbox import board_name
    from comms.threads import access

    if kind == "committee_topic" or not may_use_replies(user, request):
        return {}
    if not access(kind, obj, user).post_internal:
        return {}
    replies = list(InboxSavedReply.objects.filter(active=True))
    if not replies:
        return {}
    chosen = None
    try:
        chosen = next((r for r in replies if r.pk == int(chosen_id)), None)
    except (TypeError, ValueError):
        chosen = None
    body = ""
    if chosen is not None:
        name, home = thread_person_home(kind, obj)
        body = fill(chosen.body, name=name, home=home, board=board_name())[:5000]
    return {"replies": replies, "chosen": chosen, "body": body}


# --- 8. The daily Inbox email -----------------------------------------------------------------

DIGEST_OLDEST = 5


def digest_on(user) -> bool:
    row = InboxDigestChoice.objects.filter(user=user).first()
    return True if row is None else row.daily


def set_digest(user, *, daily: bool, request=None) -> None:
    """A board member turns the daily Inbox email on or off for their own
    login only."""
    policy.require(user, "inbox.digest")
    with transaction.atomic():
        InboxDigestChoice.objects.update_or_create(
            user=user, defaults={"daily": bool(daily), "changed_at": timezone.now()}
        )
        record_event(
            "inbox.digest_choice", actor=user, request=request, metadata={"daily": bool(daily)}
        )


def digest_body(user, today=None) -> str | None:
    """The daily email for ``user`` (plain text), or None when nothing waits
    and no reminder of theirs is due. Counts, ages, numbers and board side
    names only: no subject, sender, address or message text."""
    from django.conf import settings
    from django.urls import reverse

    from comms import inbox_ui

    today = today or _today()
    tabs = [t for t in inbox_ui.tabs(user) if t.key not in ("filed", "snoozed")]
    waiting = inbox_ui._waiting(user)
    total = waiting.count()
    due = list(my_items(user, today))
    if not total and not due:
        return None
    days = response_days()
    rows = list(waiting.order_by("imported_at", "id").values("pk", "imported_at", "topic_id")[:500])
    ages = [age(r["imported_at"], days, today) for r in rows]
    late = sum(1 for a in ages if a.level == "late")
    soon = sum(1 for a in ages if a.level == "soon")
    lines = [f"The association inbox on {today:%A, %B %-d}."]
    per_tab = ", ".join(f"{t.label} {t.count}" for t in tabs if t.count)
    lines.append(f"Waiting: {total}" + (f" ({per_tab})" if per_tab else "") + ".")
    if days:
        lines.append(
            f"Past the {days}-day response time: {late}. Past half of it (answer soon): {soon}."
        )
    if may_see_claims(user):
        c = claim_counts(waiting, user)
        lines.append(
            f"Handled by you: {c['mine']}. By others: {c['others']}. Nobody yet: {c['nobody']}."
        )
    snoozed = only_snoozed(_inbox_state(inbox_ui.visible_emails(user))).count()
    if snoozed:
        lines.append(f"Snoozed: {snoozed}.")
    if due:
        lines.append(f"Your reminders due: {len(due)}.")
    oldest = rows[:DIGEST_OLDEST]
    if oldest:
        held = claims_for([r["pk"] for r in oldest]) if may_see_claims(user) else {}
        lines.append("\nOldest waiting:")
        for r, a in zip(oldest, ages, strict=False):
            who = holder_name(held.get(r["pk"]), user) if r["pk"] in held else "nobody yet"
            handled = f", handled by {who}" if may_see_claims(user) else ""
            link = _absolute(reverse("inbox_email", args=[r["pk"]]))
            lines.append(f"- Email #{r['pk']}: {a.text}{handled}\n  {link}")
    lines.append(f"\nOpen the Inbox: {_absolute(reverse('inbox'))}")
    lines.append(
        "You get this once a day because you are on the board. You can turn it off on the "
        "Inbox page (Daily Inbox email)."
    )
    return "\n".join(lines) + f"\n\n-- \n{settings.SITE_NAME}"


def _inbox_state(queryset):
    from comms.inbox import in_state

    return in_state(queryset, InboxState.INBOX)


def digest_recipients():
    """Active board members with a login and an address who did not turn
    the daily Inbox email off."""
    from django.contrib.auth import get_user_model

    off = set(InboxDigestChoice.objects.filter(daily=False).values_list("user_id", flat=True))
    out = []
    for user in get_user_model().objects.filter(is_active=True).exclude(email="").order_by("pk"):
        if user.pk in off:
            continue
        if policy.can(user, "inbox.digest") and policy.can(user, "inbox.view"):
            out.append(user)
    return out


def send_daily(today=None) -> int:
    """One email per board member (feature on). On a test system the email
    goes to testers only, like every other email (D163, the backend)."""
    from django.core.mail import send_mail

    from comms import inbox
    from core.email import BOARD, mail_kind

    if not inbox.feature_on():
        return 0
    sent, failures = 0, 0
    for user in digest_recipients():
        try:
            body = digest_body(user, today)
        except PermissionDenied:
            continue
        if body is None:
            continue
        try:
            with mail_kind(BOARD):
                send_mail("[Board] The Inbox today", body, None, [user.email])
        except Exception:  # one failure never stops the rest
            failures += 1
            continue
        sent += 1
    record_event("inbox.digest_sent", actor=None, metadata={"sent": sent, "failed": failures})
    return sent
