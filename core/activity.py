"""What happened across the association (owner, 2026-12-02: "a board-wide
activity page would be helpful"): one newest-first feed for the board,
the manager and the auditor, on the page "What happened" (`board_activity`)
and behind the dashboard's "New since" card.

Every source reads through the same permission and scoped queryset as the
item's own page (``core.policy``, ``for_user``), so a row is never shown
to someone who could not open what it links to:

* workflow steps (``core.WorkflowEvent``, the per-subject timeline's steps,
  D110) of ARC requests, violations, owner requests, work orders, invoices
  and collection cases, each object fetched through its own scoping;
* the dashboard's "New since" sources (payments received per day, new owner
  requests, ARC submissions, imports), which ``dashboard_zones.since_lines``
  counts from these same querysets, so the two never disagree;
* votes opened and closed, meetings scheduled (executive sessions only for
  those who may read board documents, as ``Meeting.objects.for_user``),
  resolutions (an executive session's only for the same people),
  announcements and documents as the viewer's own lists show them, books
  closed, ownership recorded and ended.

Recused matters (D65; ARC per ``arc.services.is_recused``) say only that
something happened, without the matter's title, home or link. Payments are
totals per day, never per owner. Secret ballots never appear (no ballot,
choice or participation source is read).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.urls import reverse
from django.utils import timezone

from core import policy

# Who may open the page: anyone with one of these (board, manager, auditor,
# ARC reviewer). Owners have none: 404. Each row is gated by its own
# permission: an ARC reviewer sees the ARC rows plus what every owner reads
# anyway (votes, meetings, open resolutions, announcements), never money,
# requests, imports, books or people (Aikido #30).
PERMISSIONS = ("lot.view_all", "finance.view", "request.manage", "arc.view_all")

# The filter chips (``?kind=``), in this order.
KINDS = {
    "money": "Money",
    "requests": "Requests",
    "arc": "ARC",
    "violations": "Violations",
    "governance": "Governance",
    "documents": "Documents",
    "people": "People",
}
# Rows read per source before the merge (newest first): bounds a page on
# "All" while every page still lists the newest of everything.
SOURCE_LIMIT = 400
PAGE_SIZE = 50
RANGES = {"since": "Since you last signed in", "30": "Last 30 days", "all": "All"}


@dataclass
class Row:
    at: datetime.datetime
    kind: str
    text: str
    who: object = None  # a User (shown with {% actor_label %}) or a role in words
    url: str = ""
    recused: bool = False
    subject: object = None  # the matter, for the recusal pass on the page shown

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def who_is_user(self) -> bool:
        return self.who is not None and not isinstance(self.who, str)


def may_open(user) -> bool:
    return any(policy.can(user, p) for p in PERMISSIONS)


def _window(qs, field: str, since, until):
    if since is not None:
        qs = qs.filter(**{f"{field}__gt": since})
    if until is not None:
        qs = qs.filter(**{f"{field}__lte": until})
    return qs


def _noon(day: datetime.date) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))


# --- The shared "New since" sources ---------------------------------------------


def payments(user, since=None, until=None):
    """Payments received (finance viewers), as the ledger scopes them."""
    if not policy.can(user, "finance.view"):
        return None
    from ledger.models import EntryKind, LedgerEntry

    qs = LedgerEntry.objects.for_user(user).filter(kind=EntryKind.PAYMENT, reverses__isnull=True)
    return _window(qs, "created_at", since, until)


def new_requests(user, since=None, until=None):
    if not policy.can(user, "request.manage"):
        return None
    from operations.models import OwnerRequest

    return _window(OwnerRequest.objects.for_user(user), "created_at", since, until)


def arc_submissions(user, since=None, until=None):
    if not policy.can(user, "arc.view_all"):
        return None
    from arc.models import ArcRequest

    qs = ArcRequest.objects.for_user(user).filter(submitted_at__isnull=False)
    return _window(qs, "submitted_at", since, until)


def register_imports(user, since=None, until=None):
    if not policy.can(user, "ownership.manage"):
        return None
    from community.models import RegisterImport

    qs = RegisterImport.objects.filter(imported_at__isnull=False)
    return _window(qs, "imported_at", since, until)


def bank_imports(user, since=None, until=None):
    if not policy.can(user, "bank_feed.import"):
        return None
    from ledger.bankfeeds.models import ImportStatus, StatementImport

    qs = StatementImport.objects.filter(status=ImportStatus.COMMITTED)
    return _window(qs, "committed_at", since, until)


# --- The feed's sources ---------------------------------------------------------------


def _money(user, since, until) -> list[Row]:
    from django.db.models import Count, Max, Sum
    from django.db.models.functions import TruncDate

    from core.money import format_cents

    qs = payments(user, since, until)
    if qs is None:
        return []
    rows = []
    for d in (
        qs.annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(n=Count("pk"), total=Sum("amount_cents"), last=Max("created_at"))
        .order_by("-day")[:SOURCE_LIMIT]
    ):
        n = d["n"]
        rows.append(
            Row(
                d["last"],
                "money",
                f"{n} payment{'s' if n != 1 else ''} received, "
                f"{format_cents(abs(d['total'] or 0))} in all",
                url=reverse("ledger_home"),
            )
        )
    return rows


def _requests(user, since, until) -> list[Row]:
    qs = new_requests(user, since, until)
    if qs is None:
        return []
    return [
        Row(
            r.created_at,
            "requests",
            f"New owner request: {r.subject} ({r.lot.label})",
            url=reverse("request_detail", args=[r.pk]),
            subject=r,
        )
        for r in qs.select_related("lot").order_by("-created_at")[:SOURCE_LIMIT]
    ]


def _arc(user, since, until) -> list[Row]:
    qs = arc_submissions(user, since, until)
    if qs is None:
        return []
    return [
        Row(
            r.submitted_at,
            "arc",
            f"New ARC request: {r.title} ({r.lot.label})",
            url=reverse("arc_detail", args=[r.pk]),
            subject=r,
        )
        for r in qs.select_related("lot").order_by("-submitted_at")[:SOURCE_LIMIT]
    ]


def _imports(user, since, until) -> list[Row]:
    out = []
    qs = register_imports(user, since, until)
    if qs is not None:
        out += [
            Row(i.imported_at, "people", "Owner register imported", who=i.imported_by)
            for i in qs.select_related("imported_by").order_by("-imported_at")[:SOURCE_LIMIT]
        ]
    qs = bank_imports(user, since, until)
    if qs is not None:
        out += [
            Row(i.committed_at, "money", "Bank statement imported", url=reverse("ledger_home"))
            for i in qs.order_by("-committed_at")[:SOURCE_LIMIT]
        ]
    return out


# Workflow steps: workflow -> (chip, view permission, model loader, detail URL, noun).
# The arc "submit" step is the ARC submission row above (one row, as New since).
def _workflows():
    from arc.models import ArcRequest
    from compliance.models import Violation
    from ledger.models import CollectionCase
    from operations.models import Invoice, OwnerRequest, WorkOrder

    return {
        "arc": ("arc", "arc.view_all", ArcRequest, "arc_detail", "ARC request"),
        "violation": ("violations", "violation.view_all", Violation, "violation_detail", "Notice"),
        "request": ("requests", "request.manage", OwnerRequest, "request_detail", "Owner request"),
        "work_order": ("requests", "finance.view", WorkOrder, "work_order_detail", "Work order"),
        "invoice": ("money", "finance.view", Invoice, "invoice_detail", "Invoice"),
        "collection": ("money", "finance.view", CollectionCase, "collection_detail", "Collection"),
    }


SKIP_STEPS = {("arc", "submit")}


def _title(obj) -> str:
    if hasattr(obj, "vendor_id") and hasattr(obj, "number"):
        return f"{obj.number or obj.pk} from {obj.vendor.name}"
    title = getattr(obj, "title", "") or getattr(obj, "subject", "")
    if not title and hasattr(obj, "get_category_display"):
        title = obj.get_category_display()
    lot = getattr(obj, "lot", None)
    return f"{title or '#' + str(obj.pk)}" + (f" ({lot.label})" if lot is not None else "")


def _steps(user, since, until) -> list[Row]:
    from core.models import WorkflowEvent
    from core.templatetags.portal import step_label

    out = []
    for workflow, (chip, perm, model, url_name, noun) in _workflows().items():
        if not policy.can(user, perm):
            continue
        events = list(
            _window(WorkflowEvent.objects.filter(workflow=workflow), "created_at", since, until)
            .select_related("actor")
            .order_by("-created_at", "-id")[:SOURCE_LIMIT]
        )
        events = [e for e in events if (workflow, e.action) not in SKIP_STEPS]
        if not events:
            continue
        ids = {int(e.object_id) for e in events if e.object_id.isdigit()}
        manager = (
            model.objects.for_user(user) if hasattr(model.objects, "for_user") else model.objects
        )
        related = [f.name for f in model._meta.concrete_fields if f.name in ("lot", "vendor")]
        objs = {o.pk: o for o in manager.filter(pk__in=ids).select_related(*related)}
        for e in events:
            obj = objs.get(int(e.object_id)) if e.object_id.isdigit() else None
            if obj is None:
                continue  # out of this viewer's scope: never shown
            out.append(
                Row(
                    e.created_at,
                    chip,
                    f"{noun} {_title(obj)}: {step_label(e)}",
                    who=e.actor,
                    url=reverse(url_name, args=[obj.pk]),
                    subject=obj,
                )
            )
    return out


def _governance(user, since, until) -> list[Row]:
    out = []
    if policy.can(user, "vote.view"):
        from governance.models import Vote

        for v in _window(Vote.objects.filter(opened_at__isnull=False), "opened_at", since, until)[
            :SOURCE_LIMIT
        ]:
            out.append(Row(v.opened_at, "governance", f"Vote opened: {v.title}", url=_vote_url(v)))
        for v in _window(Vote.objects.filter(closed_at__isnull=False), "closed_at", since, until)[
            :SOURCE_LIMIT
        ]:
            out.append(Row(v.closed_at, "governance", f"Vote closed: {v.title}", url=_vote_url(v)))
    if policy.can(user, "meeting.view"):
        from governance.models import Meeting

        for m in _window(Meeting.objects.for_user(user), "created_at", since, until).order_by(
            "-created_at"
        )[:SOURCE_LIMIT]:
            day = timezone.localtime(m.starts_at)
            out.append(
                Row(
                    m.created_at,
                    "governance",
                    f"Meeting scheduled: {m.title}, {day:%B} {day.day}",
                    who=m.created_by,
                    url=reverse("meeting_detail", args=[m.pk]),
                )
            )
    if policy.can(user, "resolution.view"):
        from governance.models import MeetingKind
        from governance.services import visible_resolutions

        qs = visible_resolutions(user)
        if not policy.can(user, "meeting.view_executive"):
            # An executive session's resolutions, as its meeting (Meeting.for_user).
            qs = qs.exclude(meeting__kind=MeetingKind.EXECUTIVE)
        for r in _window(qs, "recorded_at", since, until).order_by("-recorded_at")[:SOURCE_LIMIT]:
            out.append(
                Row(
                    r.recorded_at,
                    "governance",
                    f"Resolution recorded: {r.number} {r.title}".replace("  ", " "),
                    who=r.recorded_by,
                    url=reverse("resolutions"),
                )
            )
    if policy.can(user, "announcement.view"):
        from comms.models import Announcement

        for a in _window(
            Announcement.objects.for_user(user), "published_at", since, until
        ).order_by("-published_at")[:SOURCE_LIMIT]:
            out.append(
                Row(
                    a.published_at,
                    "governance",
                    f"Announcement posted: {a.title}",
                    url=reverse("announcement_detail", args=[a.pk]),
                )
            )
    return out


def _vote_url(vote) -> str:
    return reverse("vote_detail", args=[vote.pk])


def _documents(user, since, until) -> list[Row]:
    if not policy.can(user, "document.view_owner"):
        return []
    from documents.models import Document

    qs = Document.objects.for_user(user).filter(archived=False)
    return [
        Row(
            d.created_at,
            "documents",
            f"Document added: {d.title}",
            url=reverse("document_detail", args=[d.pk]),
        )
        for d in _window(qs, "created_at", since, until).order_by("-created_at")[:SOURCE_LIMIT]
    ]


def _books(user, since, until) -> list[Row]:
    if not policy.can(user, "books.view"):
        return []
    from ledger.books.models import PeriodClose

    return [
        Row(
            c.closed_at,
            "money",
            f"Books closed for {c.period}",
            who=c.closed_by,
            url=reverse("books_close"),
        )
        for c in _window(PeriodClose.objects.all(), "closed_at", since, until)
        .select_related("closed_by")
        .order_by("-closed_at")[:SOURCE_LIMIT]
    ]


def _people(user, since, until) -> list[Row]:
    if not policy.can(user, "lot.view_all"):
        return []
    from community.models import Ownership

    qs = Ownership.objects.for_user(user).select_related("person", "lot")
    out = [
        Row(
            o.created_at,
            "people",
            f"Owner recorded: {o.person.display_name} at {o.lot.label}",
            url=reverse("lot_detail", args=[o.lot_id]),
        )
        for o in _window(qs, "created_at", since, until).order_by("-created_at")[:SOURCE_LIMIT]
    ]
    ended = qs.filter(end_date__isnull=False)
    if since is not None:
        ended = ended.filter(end_date__gte=timezone.localtime(since).date())
    if until is not None:
        ended = ended.filter(end_date__lte=timezone.localtime(until).date())
    out += [
        Row(
            _noon(o.end_date),
            "people",
            f"Ownership ended: {o.person.display_name} at {o.lot.label}",
            url=reverse("lot_detail", args=[o.lot_id]),
        )
        for o in ended.order_by("-end_date")[:SOURCE_LIMIT]
    ]
    return out


SOURCES = (_money, _requests, _arc, _imports, _steps, _governance, _documents, _books, _people)


def feed(user, *, since=None, until=None, kind: str = "", q: str = "") -> list[Row]:
    """Every row this person may see, newest first, optionally one chip's
    kind and a search over the row's words."""
    if not may_open(user):
        return []
    rows: list[Row] = []
    for source in SOURCES:
        rows += source(user, since, until)
    if kind in KINDS:
        rows = [r for r in rows if r.kind == kind]
    q = (q or "").strip().lower()
    if q:
        # Search only what this person may read: a recused matter is masked
        # first, so its title or home never decides a match (0.64.0 EXP-001).
        mark_recused(user, rows)
        rows = [r for r in rows if q in r.text.lower()]
    rows.sort(key=lambda r: r.at, reverse=True)
    return rows


def mark_recused(user, rows) -> None:
    """On the rows shown only (a page): a matter this person is recused from
    (D65; ARC also by its affected and neighboring homes) says only that
    something happened, without its title, home or link."""
    from arc.models import ArcRequest
    from core import conflicts

    for r in rows:
        obj = getattr(r, "subject", None)
        if obj is None:
            continue
        if isinstance(obj, ArcRequest):
            from arc.services import is_recused

            recused = is_recused(user, obj)
        else:
            recused = conflicts.own_matter(user, obj)
        if recused:
            r.text = f"Something happened on a matter you are recused from ({r.kind_label})"
            r.url, r.recused, r.who = "", True, None
