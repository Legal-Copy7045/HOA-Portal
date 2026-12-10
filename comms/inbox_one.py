"""The one Inbox (D179, owner 2026-12-08).

"I think we should combine the Owner Questions and Problems, and Inbox feature
into one Inbox - the method of communication converges." One board-side list of
conversations: owners' questions from the portal form (``OwnerRequest``) and
email to the association (``InboundEmail``, feature ``inbox``), each with a
small source label, and records requests in their own filter with their
statutory deadline (68 Pa.C.S. § 5316).

Nothing here decides, files or sends anything: it only reads, through each
kind's scoped queryset, and every action stays on the item's own page with
its own permission (``request.manage``, ``inbox.act``,
``records_request.manage``). What stays separate:

- Records requests are their own filter, never in "Needs reply", and always
  show their due date.
- ARC applications stay in the ARC review queue; an ARC reviewer sees the ARC
  email only (``InboundEmail.objects.for_user``), never owner questions.
- An unmatched sender is never an owner: their email is under "Unmatched
  senders" until a person is matched or linked by staff.

D200 (0.90.0): the page's views, toolbar and counts are ``comms.inbox_list``;
this module gives the rows.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core import features, policy
from core.scoping import system_access

RECORDS_CITATION = "68 Pa.C.S. § 5316"
SOURCE_PORTAL = "Portal form"
SOURCE_EMAIL = "Email"
QUERY_MAX = 100
# Rows of owner questions on one list; the newest kept (release review B5).
LIST_MAX = 500

# key -> (label, help)
FILTERS = {
    "needs": (
        "Needs reply",
        "Owners' questions waiting on the board, and email waiting to be sorted",
    ),
    "mine": ("Mine", "Questions assigned to you and email you are handling"),
    "owners": ("Owners", "Owners' questions and email from matched owners"),
    "vendors": (
        "Vendors",
        "Email from vendors and from known people who are not owners (tenants, former owners)",
    ),
    "unmatched": (
        "Unknown senders",
        "Email from addresses the portal does not know: never treated as an owner until matched",
    ),
    "records": (
        "Records requests",
        "Owners' requests to inspect the association's records, with the deadline "
        f"({RECORDS_CITATION})",
    ),
}
EMAIL_FILTERS = ("vendors", "unmatched")
OPEN_RECORDS_STATES = ("submitted", "in_progress")


# --- Who sees what ---------------------------------------------------------------------------


def email_on(user, request=None) -> bool:
    return features.enabled("inbox", request) and policy.can(user, "inbox.view")


def portal_on(user) -> bool:
    return policy.can(user, "request.manage")


def records_on(user, request=None) -> bool:
    return policy.can(user, "records_request.manage") and features.enabled(
        "records_requests", request
    )


def may_open(user, request=None) -> bool:
    """The Inbox page: owner questions (``request.manage``), or email with
    the feature on (``inbox.view``: board, manager, auditor, ARC reviewer)."""
    return portal_on(user) or email_on(user, request)


def unified(user, request=None) -> bool:
    """Whether the person gets the conversation filters. An ARC reviewer who
    is nothing else keeps the ARC email tabs only (as before D179)."""
    if portal_on(user):
        return True
    from comms import inbox_ui

    return email_on(user, request) and inbox_ui.sees_all(user)


def filter_keys(user, request=None) -> list[str]:
    keys = ["needs", "mine", "owners"]
    if email_on(user, request):
        keys += list(EMAIL_FILTERS)
    if records_on(user, request):
        keys.append("records")
    return keys


# --- Rows -------------------------------------------------------------------------------------


@dataclass
class Row:
    kind: str  # "request", "email" or "records"
    pk: int
    title: str
    url: str
    since: datetime.datetime
    sources: list[str] = field(default_factory=list)
    who: str = ""
    home: str = ""
    detail: str = ""
    tone: str = "neutral"
    holder: str = ""
    count: int = 1
    group: str = ""  # email: "owners", "vendors" or "unmatched"
    needs_reply: bool = False
    mine: bool = False
    own: bool = False
    phishing: bool = False
    not_checked: bool = False
    due_on: datetime.date | None = None
    # D200 (0.90.0): the list's columns.
    role: str = ""  # "Owner", "Vendor", "Unknown sender"...
    place: str = ""  # the home or the vendor's type
    preview: str = ""
    files: int = 0
    unknown: bool = False  # an email from no known person: "Match to a person or home"
    reply_by: datetime.date | None = None  # for "Reply due soonest"
    late: bool | None = None  # None: the list's waiting rule decides
    ids: list[int] = field(default_factory=list)  # every email in the row (bulk)
    phishing_reasons: list[str] = field(default_factory=list)
    tags: list = field(default_factory=list)
    snoozed_until: datetime.date | None = None
    claimable: bool = False
    vote_reply: bool = False
    bulk: bool = False  # filed automatically (bulk or marketing)
    waiting: bool = True  # False on Filed, Junk and Everything: the date instead

    @property
    def value(self) -> str:
        return ",".join(str(i) for i in (self.ids or [self.pk]))


def _clean(q: str) -> str:
    return " ".join((q or "").split())[:QUERY_MAX]


def _my_person_id(user):
    return policy.roles_for(user).person_id


def request_rows(user, *, q: str = "", closed: bool = False) -> list[Row]:
    """Owner questions (portal form, and those made from or joined by email)
    through ``OwnerRequest.objects.for_user``. Open ones, or closed ones."""
    if not portal_on(user):
        return []
    from core import conflicts
    from operations.models import OPEN_REQUEST_STATES, OwnerRequest

    qs = OwnerRequest.objects.for_user(user).select_related("lot", "assignee")
    qs = (
        qs.exclude(state__in=OPEN_REQUEST_STATES)
        if closed
        else qs.filter(state__in=OPEN_REQUEST_STATES)
    )
    q = _clean(q)
    if q:
        number = q.lstrip("#")
        match = (
            Q(subject__icontains=q)
            | Q(description__icontains=q)
            | Q(lot__street_address__icontains=q)
        )
        if number.isdigit():
            match |= Q(pk=int(number))
        qs = qs.filter(match)
    # The newest 500 (0.86.0 release review, B5: the closed list grows), shown
    # oldest first as before.
    rows = list(qs.order_by("-created_at", "-id")[:LIST_MAX])[::-1]
    if not rows:
        return []
    ids = [r.pk for r in rows]
    by_email = _requests_with_email(ids)
    # Who asked, hidden while the thread is in Anonymous mode (B6).
    from operations.services import asker_names

    names = asker_names(rows)
    me = _my_person_id(user)
    today = timezone.localdate()
    out = []
    for r in rows:
        if r.is_open and r.first_response_at is None and r.respond_by:
            if r.is_overdue:
                detail, tone = f"Response overdue since {r.respond_by:%b %-d}", "danger"
            else:
                detail = f"Respond by {r.respond_by:%b %-d}"
                tone = "warning" if (r.respond_by - today).days <= 2 else "neutral"
        else:
            detail, tone = r.get_state_display(), "info" if r.is_open else "neutral"
        made, joined = by_email.get(r.pk, (False, False))
        sources = [SOURCE_EMAIL] if made else [SOURCE_PORTAL]
        if joined and SOURCE_EMAIL not in sources:
            sources.append(SOURCE_EMAIL)
        out.append(
            Row(
                kind="request",
                pk=r.pk,
                title=f"#{r.pk} {r.subject}",
                url=reverse("request_detail", args=[r.pk]),
                since=r.created_at,
                sources=sources,
                who=names.get(r.pk, ""),
                home=r.lot.label,
                detail=detail,
                tone=tone,
                holder=(r.assignee.display_name if r.assignee_id else ""),
                role="Owner",
                place=r.lot.label,
                preview=_first_line(r.description),
                reply_by=r.respond_by,
                late=(r.is_overdue if r.respond_by else None),
                group="owners",
                # Owner 2026-12-08: nothing waits on the owner any more.
                needs_reply=r.is_open,
                mine=bool(me and r.assignee_id == me and r.is_open),
                own=conflicts.own_matter(user, r),
            )
        )
    return out


def _first_line(text: str) -> str:
    from comms.inbox_ui import FIRST_LINE_CHARS

    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:FIRST_LINE_CHARS] + ("…" if len(line) > FIRST_LINE_CHARS else "")
    return ""


def _requests_with_email(ids) -> dict[int, tuple[bool, bool]]:
    """Per question: (made from an email, an email is on its thread)."""
    from comms.models import InboxAction, InboxActionKind, ThreadMessage

    with system_access("one inbox sources"):
        made = set(
            InboxAction.objects.filter(
                kind=InboxActionKind.NEW_ITEM, subject_kind="request", subject_id__in=ids
            ).values_list("subject_id", flat=True)
        )
        joined = set(
            ThreadMessage.objects.filter(
                subject_kind="request", subject_id__in=ids, inbound_email__isnull=False
            ).values_list("subject_id", flat=True)
        )
    return {i: (i in made, i in joined) for i in ids}


def email_rows(user, request=None, *, q: str = "") -> list[Row]:
    """Waiting email, one row per conversation (``inbox_speed.group``),
    through ``InboundEmail.objects.for_user`` (an ARC reviewer: the ARC
    topic only). Each conversation is one of owners, vendors and other, or
    unmatched senders. A fixed number of queries however many rows (D200)."""
    if not email_on(user, request):
        return []
    from comms import inbox_phishing, inbox_speed, inbox_ui
    from comms.models import InboundEmail

    from comms import inbox_list

    waiting = inbox_list.email_search(inbox_ui._waiting(user), _clean(q))
    light = list(waiting.values(*inbox_speed.LIGHT, "sender_address")[: inbox_speed.GROUP_ROWS_MAX])
    groups = inbox_speed.group(light)
    if not groups:
        return []
    newest = {e.pk: e for e in waiting.filter(pk__in=[g.newest for g in groups])}
    all_ids = [i for g in groups for i in g.ids]
    sorts = sort_conversations(groups, light)
    see_claims = inbox_speed.may_see_claims(user)
    claims = inbox_speed.claims_for(all_ids) if see_claims else {}
    days = inbox_speed.response_days()
    phishing = inbox_phishing.warnings_for(list(newest.values()))
    files = files_by_email(user, all_ids)
    out = []
    for g in groups:
        e: InboundEmail | None = newest.get(g.newest)
        if e is None:
            continue
        sort = sorts[g.newest]
        holder = next((claims[i] for i in g.ids if i in claims), None)
        age = inbox_speed.age(g.oldest_at, days)
        out.append(
            Row(
                kind="email",
                pk=e.pk,
                title=e.subject or "(no subject)",
                url=reverse("inbox_email", args=[e.pk]),
                since=g.oldest_at,
                sources=[SOURCE_EMAIL],
                who=sort.who or _sender_words(e),
                detail=age.text,
                tone=age.tone,
                holder=inbox_speed.holder_name(holder, user) if holder else "",
                count=g.count,
                group=sort.group,
                needs_reply=True,
                mine=bool(holder and holder.actor_id == user.pk),
                phishing=bool(phishing.get(e.pk)),
                phishing_reasons=list(phishing.get(e.pk) or []),
                not_checked=e.auth == "not_checked",
                role=sort.role,
                place=sort.place,
                preview=inbox_ui.first_line(e),
                files=sum(files.get(i, 0) for i in g.ids),
                unknown=sort.group == "unmatched",
                reply_by=(
                    timezone.localtime(g.oldest_at).date() + datetime.timedelta(days=days)
                    if days
                    else None
                ),
                ids=list(g.ids),
                vote_reply=e.hold == "vote_reply",
            )
        )
    return out


def _sender_words(e) -> str:
    return f"{e.sender_name} <{e.sender_address}>" if e.sender_name else e.sender_address


@dataclass
class Sort:
    """Who a conversation is from, for its row and the view counts."""

    group: str  # "owners", "vendors" or "unmatched"
    role: str
    place: str = ""
    who: str = ""


def sort_conversations(groups, light) -> dict[int, Sort]:
    """Per conversation (keyed by its newest email): owners when a matched
    person (a hand link included) is on a deed today, vendors when a matched
    person is not or the sender is a vendor's address, else unmatched: never
    an owner until matched. Three queries however many conversations."""
    from comms.models import InboundEmailPerson

    if not groups:
        return {}
    address = {r["pk"]: (r.get("sender_address") or "").lower() for r in light}
    all_ids = [i for g in groups for i in g.ids]
    with system_access("one inbox matched people"):
        matched: dict[int, list] = {}
        for row in InboundEmailPerson.objects.filter(email_id__in=all_ids).select_related("person"):
            matched.setdefault(row.email_id, []).append(row.person)
    homes = _current_owner_homes({p.pk for people in matched.values() for p in people})
    vendors = _vendor_types()
    out = {}
    for g in groups:
        people = []
        for i in g.ids:
            for p in matched.get(i, []):
                if p not in people:
                    people.append(p)
        who = " or ".join(p.display_name for p in people)
        owners = [p for p in people if p.pk in homes]
        sender = address.get(g.newest, "")
        if owners:
            places = []
            for p in owners:
                for home in homes[p.pk]:
                    if home not in places:
                        places.append(home)
            out[g.newest] = Sort("owners", "Owner", ", ".join(places), who)
        elif sender in vendors:
            out[g.newest] = Sort("vendors", "Vendor", vendors[sender], who)
        elif people:
            out[g.newest] = Sort("vendors", "Known contact, not an owner", "", who)
        else:
            out[g.newest] = Sort("unmatched", "Unknown sender", "", "")
    return out


def files_by_email(user, email_ids) -> dict[int, int]:
    """The number of files per email the viewer may see (one query)."""
    from django.db.models import Count

    from comms.models import InboundAttachment

    if not email_ids:
        return {}
    return dict(
        InboundAttachment.objects.for_user(user)
        .filter(email_id__in=list(email_ids))
        .values("email_id")
        .annotate(n=Count("id"))
        .values_list("email_id", "n")
    )


def _current_owner_homes(person_ids) -> dict[int, list[str]]:
    """The people among ``person_ids`` on a home's deed today, with those
    homes."""
    if not person_ids:
        return {}
    from community.models import Ownership

    out: dict[int, list[str]] = {}
    with system_access("one inbox owners"):
        for o in Ownership.objects.active().filter(person_id__in=person_ids).select_related("lot"):
            out.setdefault(o.person_id, []).append(o.lot.label)
    return out


def _vendor_types() -> dict[str, str]:
    """Vendors' email addresses (lower case) and what each does."""
    from operations.services import vendor_types_by_email

    return vendor_types_by_email()


def records_rows(user, request=None, *, q: str = "") -> list[Row]:
    """Open records requests, soonest deadline first, each with its due date."""
    if not records_on(user, request):
        return []
    from core import conflicts
    from governance.models import RecordsRequest

    qs = (
        RecordsRequest.objects.for_user(user)
        .filter(state__in=OPEN_RECORDS_STATES)
        .select_related("requester")
    )
    q = _clean(q)
    if q:
        number = q.lstrip("#")
        match = Q(description__icontains=q)
        if number.isdigit():
            match |= Q(pk=int(number))
        qs = qs.filter(match)
    out = []
    for r in qs.order_by("due_on", "submitted_at", "id")[:500]:
        text, tone = deadline_words(r.due_on)
        out.append(
            Row(
                kind="records",
                pk=r.pk,
                title=f"Records request #{r.pk}",
                url=reverse("records_request_detail", args=[r.pk]),
                since=r.submitted_at,
                sources=[SOURCE_PORTAL],
                who=r.requester.display_name,
                detail=text,
                tone=tone,
                own=conflicts.own_matter(user, r),
                due_on=r.due_on,
                role="Records request",
                preview=_first_line(r.description),
                reply_by=r.due_on,
                late=bool(r.due_on and r.due_on < timezone.localdate()),
            )
        )
    return out


def deadline_words(due_on, today=None) -> tuple[str, str]:
    """A records request's deadline in words and a tone (text says what the
    color says)."""
    if due_on is None:
        return "No due date set", "warning"
    today = today or timezone.localdate()
    left = (due_on - today).days
    when = f"{due_on:%b %-d, %Y}"
    if left < 0:
        return f"Past due since {when} ({-left} day{'s' if left != -1 else ''})", "danger"
    if left == 0:
        return f"Due today, {when}", "danger"
    if left <= 3:
        return f"Due {when}: {left} day{'s' if left != 1 else ''} left", "warning"
    return f"Due {when}: {left} days left", "neutral"


# --- The page ---------------------------------------------------------------------------------


def _keep(row: Row, key: str) -> bool:
    if key == "needs":
        return row.needs_reply
    if key == "mine":
        return row.mine
    if key in ("owners", "vendors", "unmatched"):
        return row.group == key
    return False


def rows_for(user, request=None, *, key: str = "needs", q: str = "", closed: bool = False):
    """The rows of one conversation view (``FILTERS`` key), unsorted: owner
    questions and email for Needs reply, Mine and Owners; email only for
    Vendors and Unknown senders; records requests on their own."""
    if key == "records":
        return records_rows(user, request, q=q)
    if key == "owners" and closed:
        return request_rows(user, q=q, closed=True)
    rows = []
    if key in ("needs", "mine", "owners"):
        rows += request_rows(user, q=q)
    rows += email_rows(user, request, q=q)
    return [r for r in rows if _keep(r, key)]


# --- Old addresses ----------------------------------------------------------------------------


def from_requests_query(params) -> str:
    """The Inbox address for an old board "Owner questions and problems"
    link (``/requests/`` with its show, assigned and q parameters)."""
    from urllib.parse import urlencode

    query = {"view": "mine" if params.get("assigned") == "1" else "owners"}
    if params.get("show") == "closed" and query["view"] == "owners":
        query["closed"] = "1"
    q = _clean(params.get("q", ""))
    if q:
        query["q"] = q
    return reverse("inbox") + "?" + urlencode(query)


# --- Turn an email into an owner question in one step ----------------------------------------


def question_target(email, actor, *, own_too: bool = False):
    """``(person, lot)`` when "Turn into an owner question" can save at once:
    the email waits, exactly one person is confirmed as its sender
    (``inbox_ui.trusted_people``: the portal's own match, checked or from an
    address known for them; never one linked by hand), they have a login and
    exactly one home, and they are not the actor's own household. Otherwise
    None (the prefilled "Make it a new item" form is the way)."""
    from comms import inbox_ui
    from comms.inbox import current_state
    from comms.models import InboxState
    from core import conflicts

    if not (policy.can(actor, "inbox.act") and policy.can(actor, "request.manage")):
        return None
    if current_state(email) != InboxState.INBOX:
        return None
    people = inbox_ui.trusted_people(email)
    if len(people) != 1 or not people[0].user_id:
        return None
    person = people[0]
    if not own_too and conflicts.own_matter(actor, person):
        return None
    lots = inbox_ui.lots_of(person)
    if len(lots) != 1:
        return None
    return person, lots[0]


def turn_into_question(email, actor, *, request=None):
    """Make the owner question from the email in one step (the email's
    subject and text, in the sender's name, their one home): the same
    ``inbox_ui.make_new_item`` as the prefilled form's Save, so every rule of
    it holds (``request.manage`` and ``inbox.act``, own household refused,
    the email part of the question from now on). Audited
    ``inbox.to_question``."""
    from comms import inbox_ui
    from core import conflicts

    policy.require(actor, "inbox.act")
    policy.require(actor, "request.manage")
    target = question_target(email, actor, own_too=True)
    if target is not None:
        # D65: one's own household's email is another board member's to turn
        # into a question (audited refusal, nothing saved).
        conflicts.refuse(
            actor,
            target[0],
            area="Inbox",
            action="to_question",
            request=request,
            error=inbox_ui.InboxUIError,
            message="This email is from your own household, so another board member or the "
            "manager turns it into a question.",
        )
    if target is None:
        raise inbox_ui.InboxUIError(
            "This email cannot be turned into a question in one step: open "
            "“Make it a new item” to choose the person and the home."
        )
    person, lot = target
    data = inbox_ui.new_item_prefill(email, "request", actor)
    data.update({"person": person.pk, "lot": lot.pk})
    from django.db import transaction

    with transaction.atomic():
        item = inbox_ui.make_new_item(email, "request", actor, data=data, request=request)
        _audit_to_question(email, item, actor, request)
    return item


def _audit_to_question(email, item, actor, request) -> None:
    from audit.services import record_event

    record_event(
        "inbox.to_question",
        actor=actor,
        request=request,
        target=item,
        metadata={"email_id": email.pk, "item_id": item.pk},
    )
