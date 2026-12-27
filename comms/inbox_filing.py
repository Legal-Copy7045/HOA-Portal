"""Filing Inbox email under items (0.73.0, owner 2026-12-04).

Two pieces share one registry of item kinds (``KINDS``):

- The item picker on an email's page ("Add to an item"): the items of the
  person the email is from, or of their homes, newest activity first, open
  ones only until "Show closed" is ticked; with no matched person, a search by
  home, person or title. Every row comes through the actor's own scoped
  queryset, and only items the actor may act on (staff on that item, never
  their own matter) are offered; a forced number is still fetched through
  scoping when posted (404).
- "File under…" from the Inbox list: several emails, one item of any kind.
  An item with a thread (owner request, ARC request, notice, work order) gets
  each email through ``comms.inbox.add_to_thread`` with every one of its rules
  (written as the person only when ``may_write_as`` allows; otherwise an
  internal note "Received by email from <sender> and filed by <actor>";
  confirm for mail the server could not check; never the actor's own matter;
  audit). An item without one (event, meeting, agenda item, resolution,
  committee topic, vendor, contract) gets an ``InboxAction`` ``file_under``:
  its board-side "Related emails" list. One bad email never stops the rest.

Records stay append-only; audit metadata carries ids and kinds only."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, Q
from django.http import Http404

from audit.services import record_event
from comms.models import InboundEmail, InboxAction, InboxActionKind, InboxState, ThreadMessage
from core import conflicts, policy
from core.scoping import system_access

# How many emails one "File under…" takes at once (the Inbox page size).
MAX_BULK = 50
# How many rows the picker and its search show.
PICK_LIMIT = 40
SEARCH_PER_KIND = 15  # rows read per kind before the per-row checks (review F2)
SEARCH_MAX = 100


class FilingError(ValueError):
    """A refused filing; the message is safe to show."""


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    perm: str  # what the actor needs to act on the item (plus ``inbox.file_many`` / ``inbox.act``)
    thread: bool  # the email goes on the item's thread (else its Related emails list)
    url_name: str


KINDS: dict[str, Kind] = {
    k.key: k
    for k in (
        Kind("request", "Owner request", "request.manage", True, "request_detail"),
        Kind("arc", "ARC request", "arc.intake", True, "arc_detail"),
        Kind("violation", "Compliance notice", "violation.manage", True, "violation_detail"),
        Kind("work_order", "Work order", "workorder.manage", True, "work_order_detail"),
        Kind(
            "committee_topic",
            "Committee topic",
            "committee.view_all",
            False,
            "committee_topic_detail",
        ),
        Kind("event", "Event", "calendar.manage", False, "event_detail"),
        Kind("meeting", "Meeting", "meeting.manage", False, "meeting_detail"),
        Kind("agenda_item", "Agenda item", "agenda.prepare", False, "agenda_item"),
        Kind("resolution", "Board resolution", "resolution.view", False, "resolutions"),
        Kind("vendor", "Vendor", "vendor.manage", False, "vendor_detail"),
        Kind("contract", "Contract", "contract.manage", False, "contract_detail"),
    )
}
# The kinds "Add to an item" on one email offers (a thread to add to).
THREAD_KINDS = tuple(k for k, v in KINDS.items() if v.thread)
# Kinds tied to a home (the picker for a matched person).
HOME_KINDS = ("request", "arc", "violation")


@dataclass
class Choice:
    """One row of the picker."""

    kind: str
    pk: int
    title: str
    status: str
    closed: bool
    last_activity: object = None
    home: str = ""
    kind_label: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def value(self) -> str:
        return f"{self.kind}:{self.pk}"

    @property
    def number(self) -> str:
        return f"#{self.pk}"


# --- Fetching one item through scoping -----------------------------------------------------


def _model(kind: str):
    from comms import threads

    if kind in threads.KINDS:
        return threads._model(kind)
    if kind == "event":
        from comms.models import Event

        return Event
    if kind == "meeting":
        from governance.models import Meeting

        return Meeting
    if kind == "agenda_item":
        from governance.models_agenda import AgendaItem

        return AgendaItem
    if kind == "resolution":
        from governance.models import Resolution

        return Resolution
    if kind == "vendor":
        from operations.models import Vendor

        return Vendor
    if kind == "contract":
        from operations.models import Contract

        return Contract
    raise Http404


def _scoped(kind: str, user):
    """The kind's rows ``user`` may read (scoped; none when they lack the
    kind's permission)."""
    spec = KINDS.get(kind)
    if spec is None or not policy.can(user, spec.perm):
        return None  # nothing of this kind for this person
    model = _model(kind)
    if kind == "work_order" or kind == "vendor" or kind == "contract":
        return model.objects.all()  # board-side lists; the permission is the scope
    if kind == "committee_topic":
        return model.objects.select_related("committee")  # committee.view_all reads every one
    if kind == "resolution":
        return model.objects.all()  # adopted resolutions are community records
    if kind in HOME_KINDS:
        return model.objects.for_user(user).select_related("lot")  # review F2
    return model.objects.for_user(user)


def item_for(kind: str, pk, user):
    """One item through the actor's scoping: 404 when it is out of scope, the
    kind is unknown or the actor may not act on that kind."""
    if kind not in KINDS:
        raise Http404
    try:
        pk = int(pk)
    except (TypeError, ValueError) as exc:
        raise Http404 from exc
    if kind in THREAD_KINDS:
        from comms import threads

        return threads.subject_for(kind, pk, user)  # its own scoping, 404 outside
    qs = _scoped(kind, user)
    obj = qs.filter(pk=pk).first() if qs is not None else None
    if obj is None:
        raise Http404
    return obj


def may_act_on(kind: str, obj, user) -> bool:
    """Staff on that item and not the actor's own matter (D65)."""
    spec = KINDS.get(kind)
    if spec is None or not policy.can(user, spec.perm):
        return False
    if spec.thread:
        from comms import threads

        if not threads.access(kind, obj, user).post_internal:
            return False
    return not conflicts.own_matter(user, obj)


# --- Describing an item --------------------------------------------------------------------


def _closed(kind: str, obj) -> bool:
    state = getattr(obj, "state", "")
    if kind == "request":
        from operations.models import OPEN_REQUEST_STATES

        return state not in OPEN_REQUEST_STATES
    if kind == "arc":
        from arc.models import OPEN_STATES

        return state not in OPEN_STATES
    if kind == "violation":
        return state in ("cured", "upheld", "dismissed", "closed")
    if kind == "work_order":
        return state in ("completed", "closed", "cancelled")
    if kind == "committee_topic":
        return bool(obj.closed)
    if kind == "event":
        from django.utils import timezone

        return bool(obj.cancelled) or (obj.ends_at or obj.starts_at) < timezone.now()
    if kind == "meeting":
        return obj.status != "scheduled"
    if kind == "agenda_item":
        from governance.models_agenda import OPEN_STATES

        return state not in OPEN_STATES
    if kind == "resolution":
        return False
    if kind == "vendor":
        return not obj.active
    if kind == "contract":
        return state in ("ended", "rejected", "void", "cancelled", "expired")
    return False


def _status(kind: str, obj) -> str:
    for attr in ("get_state_display", "get_status_display"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                return str(fn())
            except (TypeError, ValueError):  # a plain CharField without choices
                break
    if kind == "committee_topic":
        return "Closed" if obj.closed else "Open"
    if kind == "vendor":
        return "Active" if obj.active else "Inactive"
    if kind == "event":
        return "Canceled" if obj.cancelled else "Scheduled"
    if kind == "resolution":
        return f"Adopted {obj.adopted_on:%b %-d, %Y}"
    state = getattr(obj, "state", "")
    return str(state).replace("_", " ").capitalize() if state else ""


def title_of(kind: str, obj) -> str:
    if kind == "request":
        return obj.subject
    if kind == "violation":
        return obj.get_category_display()
    if kind == "vendor":
        return obj.name
    if kind == "resolution":
        return f"{obj.number}: {obj.title}"
    return getattr(obj, "title", "") or str(obj)


def _home(kind: str, obj) -> str:
    lot = getattr(obj, "lot", None) if kind in HOME_KINDS else None
    return lot.label if lot is not None else ""


def _last_activity(kind: str, objs: list) -> dict:
    """The newest thread message per item (else its last state change or
    creation)."""
    out = {}
    if KINDS[kind].thread and objs:
        with system_access("inbox picker activity"):
            rows = (
                ThreadMessage.objects.filter(subject_kind=kind, subject_id__in=[o.pk for o in objs])
                .values("subject_id")
                .annotate(last=Max("created_at"))
            )
            out = {r["subject_id"]: r["last"] for r in rows}
    for o in objs:
        base = (
            getattr(o, "state_changed_at", None)
            or getattr(o, "created_at", None)
            or getattr(o, "recorded_at", None)
        )
        last = out.get(o.pk)
        out[o.pk] = max(x for x in (last, base) if x is not None) if (last or base) else None
    return out


def describe(kind: str, objs: list) -> list[Choice]:
    activity = _last_activity(kind, objs)
    return [
        Choice(
            kind=kind,
            pk=o.pk,
            title=title_of(kind, o),
            status=_status(kind, o),
            closed=_closed(kind, o),
            last_activity=activity.get(o.pk),
            home=_home(kind, o),
            kind_label=KINDS[kind].label,
        )
        for o in objs
    ]


def _sorted(choices: list[Choice]) -> list[Choice]:
    import datetime

    floor = datetime.datetime.min.replace(tzinfo=datetime.UTC)
    return sorted(
        choices, key=lambda c: (c.closed, -(c.last_activity or floor).timestamp(), c.kind, -c.pk)
    )


# --- The picker on one email ---------------------------------------------------------------


def _lot_ids(people) -> set[int]:
    from community.models import Ownership

    ids = [p.pk for p in people]
    if not ids:
        return set()
    with system_access("inbox picker homes"):
        return set(
            Ownership.objects.active().filter(person_id__in=ids).values_list("lot_id", flat=True)
        )


def items_for_people(people, actor, *, kinds=THREAD_KINDS) -> list[Choice]:
    """The items of ``people`` (the email's matched people) and of their
    homes, through the actor's scoping, that the actor may act on; open ones
    first, newest activity first."""
    people = [p for p in people if p is not None]
    if not people:
        return []
    lots = _lot_ids(people)
    person_ids = {p.pk for p in people}
    user_ids = {p.user_id for p in people if getattr(p, "user_id", None)}
    out: list[Choice] = []
    for kind in kinds:
        qs = _scoped(kind, actor)
        if qs is None:
            continue
        if kind == "request":
            qs = qs.filter(Q(lot_id__in=lots) | Q(requested_by_id__in=user_ids))
        elif kind == "arc":
            qs = qs.filter(Q(lot_id__in=lots) | Q(applicant_id__in=person_ids))
        elif kind == "violation":
            qs = qs.filter(lot_id__in=lots)
        elif kind == "work_order":
            from operations.models import OwnerRequest

            with system_access("inbox picker work orders"):
                wo_ids = list(
                    OwnerRequest.objects.filter(
                        Q(lot_id__in=lots) | Q(requested_by_id__in=user_ids),
                        work_order__isnull=False,
                    ).values_list("work_order_id", flat=True)
                )
            qs = qs.filter(pk__in=wo_ids)
        else:
            continue
        objs = [o for o in qs.order_by("-pk")[:PICK_LIMIT] if may_act_on(kind, o, actor)]
        out.extend(describe(kind, objs))
    return _sorted(out)


_SEARCH_FIELDS = {
    "request": ("subject", "lot__street_address"),
    "arc": ("title", "lot__street_address"),
    "violation": ("lot__street_address", "description"),
    "work_order": ("title",),
    "committee_topic": ("title", "committee__name"),
    "event": ("title",),
    "meeting": ("title",),
    "agenda_item": ("title",),
    "resolution": ("title", "number"),
    "vendor": ("name",),
    "contract": ("title", "vendor__name"),
}


def search(q: str, actor, *, kinds=None) -> list[Choice]:
    """Items the actor may act on whose title or home matches ``q``, or that
    belong to a person whose name matches it (scoped; at most ``PICK_LIMIT``)."""
    q = " ".join((q or "").split())[:SEARCH_MAX]
    if len(q) < 2:
        return []
    kinds = [k for k in (kinds or KINDS) if k in KINDS]
    out: dict[str, Choice] = {}
    for kind in kinds:
        qs = _scoped(kind, actor)
        if qs is None:
            continue
        cond = Q()
        for name in _SEARCH_FIELDS[kind]:
            cond |= Q(**{f"{name}__icontains": q})
        if q.isdigit():
            cond |= Q(pk=int(q))
        objs = [
            o
            for o in qs.filter(cond).order_by("-pk")[:SEARCH_PER_KIND]
            if may_act_on(kind, o, actor)
        ]
        for c in describe(kind, objs):
            out[c.value] = c
    # A person's name: their items and their homes' (through scoping).
    from community.models import Person

    people = list(
        Person.objects.for_user(actor)
        .filter(merged_into__isnull=True)
        .filter(Q(display_name__icontains=q) | Q(legal_name__icontains=q))[:10]
    )
    for c in items_for_people(people, actor, kinds=[k for k in kinds if k in THREAD_KINDS]):
        out.setdefault(c.value, c)
    return _sorted(list(out.values()))[:PICK_LIMIT]


def parse_choice(value: str) -> tuple[str, int]:
    kind, _, pk = (value or "").partition(":")
    if kind not in KINDS or not pk.isdigit():
        raise FilingError("Choose the item.")
    return kind, int(pk)


# --- Filing several emails under one item ----------------------------------------------------


def may_file_many(user) -> bool:
    return policy.can(user, "inbox.file_many")


def _staff_note(email: InboundEmail, actor) -> str:
    from core.people import display_name

    sender = (email.sender_name or "").strip()
    sender = f"{sender} <{email.sender_address}>" if sender else email.sender_address
    return f"(Received by email from {sender} and filed by {display_name(actor)}.)\n\n"


@dataclass
class Outcome:
    email_id: int
    ok: bool
    message: str


def check_item(kind: str, subject_id, actor, *, request=None):
    """The item to file under, through scoping (404), never the actor's own
    matter (audited refusal) and only one they may act on."""
    obj = item_for(kind, subject_id, actor)  # 404 out of scope
    conflicts.refuse(
        actor, obj, area="Inbox", action="file_under", request=request, error=FilingError
    )
    if not may_act_on(kind, obj, actor):
        raise PermissionDenied("inbox file under")
    return obj


def file_under(
    emails, actor, *, kind: str, subject_id, confirmed: bool = False, request=None, tags=()
):
    """File each of ``emails`` (InboundEmail rows fetched through the actor's
    scoping) under one item. Returns ``(item, [Outcome])``: one bad email
    never stops the rest. Raises FilingError / PermissionDenied / Http404 for
    the item itself (nothing is filed then)."""
    policy.require(actor, "inbox.file_many")
    emails = list(emails)
    if not emails:
        raise FilingError("Choose at least one email.")
    if len(emails) > MAX_BULK:
        raise FilingError(f"File at most {MAX_BULK} emails at once.")
    spec = KINDS.get(kind)
    if spec is None:
        raise FilingError("Choose the item.")
    obj = check_item(kind, subject_id, actor, request=request)
    results = []
    from comms import inbox_speed

    for email in emails:
        # D65 (coordinator 2026-12-04): an email from the actor's own household
        # is refused on its own, audited, and the rest go on.
        if inbox_speed.own_household(actor, email):
            from comms import inbox_ui

            conflicts.audit_refusal(
                actor,
                inbox_ui.people_of(email)[0],
                area="Inbox",
                action="file_under",
                request=request,
            )
            results.append(
                Outcome(
                    email.pk,
                    False,
                    "From your own household: another board member or the manager files it.",
                )
            )
            continue
        try:
            if spec.thread:
                _to_thread(email, actor, kind, obj, confirmed=confirmed, request=request, tags=tags)
            else:
                _to_related(email, actor, kind, obj, request=request, tags=tags)
        except (ValueError, PermissionDenied, Http404) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Not allowed."
            results.append(Outcome(email.pk, False, message or "That could not be done."))
        else:
            results.append(Outcome(email.pk, True, "Filed."))
    return obj, results


def _to_thread(email, actor, kind, obj, *, confirmed: bool = False, request, tags=()) -> None:
    from comms import inbox, inbox_receive

    # Owner 2026-12-04 (review F1): in bulk, mail the server could not check is
    # always the actor's internal note, never posted as the sender; opened on
    # its own it can still be confirmed and posted as the owner.
    staff_only = email.auth != "checked"
    person = None
    if not staff_only:
        with system_access("inbox people"):
            rows = list(email.people.select_related("person__user"))
        matched = [r.person for r in rows if r.linked_by_id is None]
        # Written as the person only when exactly one matched person may be the
        # writer (add_to_thread's may_write_as); otherwise the actor's internal note.
        writers = [p for p in matched if inbox_receive.may_write_as(email, p, rows)]
        if len(writers) == 1:
            person = writers[0]
    message = inbox.add_to_thread(
        email,
        actor,
        kind=kind,
        subject_id=obj.pk,
        person=person,
        request=request,
        staff_note=_staff_note(email, actor),
        staff_only=staff_only,
    )
    if tags:
        from comms import inbox_tags

        with system_access("inbox tags"):
            action = InboxAction.objects.filter(thread_message=message).first()
        if action is not None:
            inbox_tags.attach(action, tags)


def _to_related(email, actor, kind, obj, *, request, tags=()) -> None:
    from comms import inbox, inbox_staff_reply

    with transaction.atomic(), system_access("inbox file under"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise FilingError("Not found.")
        # As every add and delete: one step at a time on an email.
        inbox_staff_reply._lock(email.pk)
        state = inbox.current_state(email)
        if state == InboxState.JUNK_DELETED:
            raise FilingError("This email was deleted as junk.")
        if InboxAction.objects.filter(
            email=email, kind=InboxActionKind.FILE_UNDER, subject_kind=kind, subject_id=obj.pk
        ).exists():
            raise FilingError("Already filed under this item.")
        action = InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.FILE_UNDER,
            actor=actor,
            # An email already on a thread stays "part of an item".
            state="" if state == InboxState.ON_THREAD else InboxState.FILED,
            subject_kind=kind,
            subject_id=obj.pk,
        )
        if tags:
            from comms import inbox_tags

            inbox_tags.attach(action, tags)
    metadata = {"email_id": email.pk, "kind": kind, "object_id": obj.pk}
    if tags:
        metadata["tag_ids"] = ",".join(str(t.pk) for t in sorted(tags, key=lambda t: t.pk))
    record_event(
        "inbox.filed_under",
        actor=actor,
        request=request,
        target=obj if hasattr(obj, "_meta") else None,
        metadata=metadata,
    )


# --- An item's "Related emails" (board side) -------------------------------------------------


def related_emails(kind: str, obj, user, request=None) -> list[dict]:
    """Emails filed under ``obj`` with "File under…": only for those who see
    the Inbox's rows (board, manager, auditor; owners never), and not in
    Homeowner Mode (review F7). Every item of the kind is loaded once per
    request (two queries), so a list such as Resolutions never queries per
    row (review F3)."""
    if obj is None or kind not in KINDS or not policy.can(user, "inbox.view"):
        return []
    if request is not None and hasattr(request, "session"):
        from core.my_items import HOME, view_side

        if view_side(request) == HOME:
            return []
    cache = getattr(request, "_related_emails", None) if request is not None else None
    if cache is None:
        cache = {}
        if request is not None:
            request._related_emails = cache
    if kind not in cache:
        cache[kind] = _related_by_item(kind, user)
    return [{"email": e} for e in cache[kind].get(obj.pk, [])]


def _related_by_item(kind: str, user) -> dict[int, list]:
    from comms.inbox import in_state

    with system_access("inbox related emails"):
        pairs = list(
            InboxAction.objects.filter(
                kind=InboxActionKind.FILE_UNDER, subject_kind=kind
            ).values_list("subject_id", "email_id")
        )
    if not pairs:
        return {}
    rows = InboundEmail.objects.for_user(user)
    junk = in_state(rows, InboxState.JUNK_DELETED).values("pk")
    emails = {
        e.pk: e
        for e in rows.filter(pk__in={e for _, e in pairs})
        .exclude(pk__in=junk)
        .order_by("-received_at", "-id")
    }
    out: dict[int, list] = {}
    for subject_id, email_id in pairs:
        if email_id in emails and emails[email_id] not in out.setdefault(subject_id, []):
            out[subject_id].append(emails[email_id])
    for items in out.values():
        items.sort(key=lambda e: (e.received_at, e.pk), reverse=True)
    return out


def file_many(emails, actor, *, tags, request=None) -> list[Outcome]:
    """File each of ``emails`` with ``tags`` (at least one). One bad email never
    stops the rest."""
    from comms import inbox_tags, inbox_ui

    policy.require(actor, "inbox.file_many")
    emails = list(emails)
    if not emails:
        raise FilingError("Choose at least one email.")
    if len(emails) > MAX_BULK:
        raise FilingError(f"File at most {MAX_BULK} emails at once.")
    if not tags:
        raise inbox_tags.TagError("Choose at least one tag.")
    results = []
    for email in emails:
        try:
            inbox_ui.file_email(email, actor, request=request, tags=tags)
        except (ValueError, PermissionDenied, Http404) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Not allowed."
            results.append(Outcome(email.pk, False, message or "That could not be done."))
        else:
            results.append(Outcome(email.pk, True, "Filed."))
    return results
