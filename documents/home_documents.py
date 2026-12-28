"""Every document about one home, on that home's page (D-HOME-DOCS, owner
2026-12-13: "the board should see every document, a homeowner should see
those they are entitled to - so not previous owner's documents").

One list, newest first in groups, of the files stored for the home and the
documents made for it, each linked to its own download (which checks access
again and audits the download):

* library documents filed for the home (``documents.Document`` with the
  home; D194 ownership eras and "goes with the home");
* architectural requests: plans and photos (never one taken off a draft),
  each decision letter;
* violation notices: the notice letter and the photos;
* owner requests: their photos and files;
* resale certificates: each certificate issued (the current one and every
  superseded correction, D-RESALE-CORRECT);
* account and ownership changes: the recorded deed sent with a request;
* for the board: charge-back supporting files, collection legal files, and
  the Paper mail letters mailed to the home.

Who sees what: every source is read through the reader's own scoped
queryset (``for_user``), so out of scope is never listed, and an owner's
scope is their own period of the home (``core.scoping.owner_era_q``): never
a previous or later owner's matters. A board member, manager or auditor
(``lot.view_all``) sees every document of every period, except on their own
home, which reads as the homeowner's view (D65, ``own_records``). Each
source applies the same rule as the page it comes from (an ARC draft's files
only for the applicant's side, a deed only for those who may read it, the
board's files only with the board's permission). Reads only.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db.models import BooleanField, Case, Prefetch, Q, When
from django.urls import reverse
from django.utils import timezone

from core import conflicts, policy
from core.scoping import own_records, system_access

# The groups, in the order the page shows them.
GROUPS = (
    ("library", "Filed for this home"),
    ("arc", "Architectural requests"),
    ("violation", "Violation notices"),
    ("request", "Owner requests"),
    ("resale", "Resale certificates"),
    ("account", "Account and ownership changes"),
    ("money", "Charge-backs and collections"),
    ("mail", "Letters mailed"),
)
GROUP_LABELS = dict(GROUPS)


@dataclass
class HomeDocument:
    group: str
    title: str
    at: datetime.datetime
    url: str
    source: str = ""  # the matter it belongs to ("Architectural request #12: Shed")
    source_url: str = ""
    note: str = ""  # "Superseded", "Removed by the owner" ...

    @property
    def group_label(self) -> str:
        return GROUP_LABELS.get(self.group, self.group)


@dataclass
class View:
    user: object
    lot: object
    staff: bool  # the board's view: every period of the home

    def scoped(self, model):
        qs = model.objects.for_user(self.user)
        return qs if self.staff else own_records(qs, self.user)


def _aware(day) -> datetime.datetime:
    if isinstance(day, datetime.datetime):
        return day
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))


def _files(objs, *, exclude_ids=frozenset(), labels=None):
    """(object, attachment) for the objects' stored files that can be
    downloaded (a file that failed its scan is never listed); ``labels``:
    only files with these labels."""
    from documents.attachments import _owner_key
    from documents.models import Attachment, AttachmentScan
    from documents.services import scan_allows_download

    by_key = {_owner_key(o): o for o in objs}
    if not by_key:
        return []
    owner_type = next(iter(by_key))[0]
    with system_access("home documents: files of matters already in scope"):
        rows = Attachment.objects.filter(
            owner_type=owner_type, owner_id__in=[k[1] for k in by_key]
        ).prefetch_related(
            Prefetch("scans", queryset=AttachmentScan.objects.order_by("-scanned_at", "-id"))
        )
        if labels is not None:
            rows = rows.filter(label__in=list(labels))
        out = []
        for a in rows:
            scans = list(a.scans.all())
            result = scans[0].result if scans else a.scan_result
            if a.pk in exclude_ids or not scan_allows_download(result):
                continue
            out.append((by_key[(a.owner_type, a.owner_id)], a))
    return out


# --- Sources ----------------------------------------------------------------------------------


def _library(v: View) -> list[HomeDocument]:
    from documents.models import Document

    if not policy.can(v.user, "document.view_owner"):
        return []
    docs = v.scoped(Document).filter(lot=v.lot, archived=False, current_version__isnull=False)
    return [
        HomeDocument(
            "library",
            d.title,
            _aware(d.dated_on or d.created_at),
            reverse("document_detail", args=[d.pk]),
            note="Goes with the home" if d.transfers_with_lot else "",
        )
        for d in docs.select_related("current_version")
    ]


def _arc(v: View) -> list[HomeDocument]:
    from arc import services as arc
    from arc.models import ArcRequest, Decision

    reqs = list(v.scoped(ArcRequest).filter(lot=v.lot))
    if v.staff:
        reqs = [r for r in reqs if r.state != "draft"]  # still the owner's to send
    if not reqs:
        return []
    out = []
    removed = arc.removed_file_ids_for(reqs)
    for r, a in _files(reqs, exclude_ids=removed):
        out.append(
            HomeDocument(
                "arc",
                a.label or a.original_filename,
                a.uploaded_at,
                reverse("arc_file", args=[r.pk, a.pk]),
                f"Architectural request #{r.pk}: {r.title}",
                reverse("arc_detail", args=[r.pk]),
                note=a.original_filename if a.label else "",
            )
        )
    with system_access("home documents: decisions of requests already in scope"):
        decisions = list(Decision.objects.filter(request__in=reqs).select_related("request"))
    for d in decisions:
        r = d.request
        out.append(
            HomeDocument(
                "arc",
                "Appeal decision letter" if d.is_appeal else "Decision letter",
                d.decided_at,
                reverse("arc_letter", args=[r.pk, d.pk]),
                f"Architectural request #{r.pk}: {r.title}",
                reverse("arc_detail", args=[r.pk]),
                note=d.get_outcome_display(),
            )
        )
    return out


def _violations(v: View) -> list[HomeDocument]:
    from comms.threads import in_owners_era
    from compliance.models import Violation

    items = v.scoped(Violation).filter(lot=v.lot)
    joined_later = []
    if not v.staff:
        # Only the owner's own period (review EXP-001): an open violation a
        # buyer inherits stays on its own page, but the seller's notice and
        # photos are not listed among the buyer's documents.
        from core.scoping import owner_era_q

        # The era is the notice's, as in Violation.scope_for_owner.
        roles = policy.roles_for(v.user)
        ours = owner_era_q(roles, created_field="noticed_at", late=False) | Q(
            pk__in=Violation.noticed_in_former_time(roles)
        )
        era = Case(When(ours, then=True), default=False, output_field=BooleanField())
        items = list(items.filter(noticed_at__isnull=False).annotate(own_era=era))
        # Someone who became an owner after the notice: what came in their own time (#765).
        joined_later = [x for x in items if not x.own_era]
        items = [x for x in items if x.own_era]
    from compliance import services as compliance

    out = []
    for x in [*items, *joined_later]:
        for part in compliance.letters_for(x, v.user):
            at = compliance.letter_moment(x, part, reader=v.user)
            if x in joined_later and (part == "notice" or not in_owners_era(x.lot_id, at, v.user)):
                continue
            out.append(
                HomeDocument(
                    "violation",
                    compliance.LETTERS[part],
                    at,
                    reverse("violation_letter", args=[x.pk])
                    + ("" if part == "notice" else f"?letter={part}"),
                    f"Notice #{x.pk}: {x.get_category_display()}",
                    reverse("violation_detail", args=[x.pk]),
                )
            )
    from compliance.services import readable_files

    for x, a in _files(items):
        if not v.staff and not readable_files(v.user, x, [a]):
            continue  # the former owner's own photo (#706)
        out.append(
            HomeDocument(
                "violation",
                a.label or a.original_filename,
                a.uploaded_at,
                reverse("violation_file", args=[x.pk, a.pk]),
                f"Notice #{x.pk}: {x.get_category_display()}",
                reverse("violation_detail", args=[x.pk]),
                note=a.original_filename if a.label else "",
            )
        )
    return out


def _requests(v: View) -> list[HomeDocument]:
    from operations.models import OwnerRequest

    items = list(v.scoped(OwnerRequest).filter(lot=v.lot))
    return [
        HomeDocument(
            "request",
            a.label or a.original_filename,
            a.uploaded_at,
            reverse("request_file", args=[r.pk, a.pk]),
            f"Owner request #{r.pk}: {r.subject}"
            if getattr(r, "subject", "")
            else f"Owner request #{r.pk}",
            reverse("request_detail", args=[r.pk]),
            note=a.original_filename if a.label else "",
        )
        for r, a in _files(items)
    ]


def _resale(v: View) -> list[HomeDocument]:
    from ledger.models import ResaleCertificateRevision, ResaleRequest

    out = []
    issued = list(v.scoped(ResaleRequest).filter(lot=v.lot, state="issued"))
    ResaleRequest.fill_numbers(issued)
    by_request: dict[int, list] = {}
    with system_access("home documents: certificates of requests already in scope"):
        for rev in ResaleCertificateRevision.objects.filter(
            resale_id__in=[r.pk for r in issued]
        ).order_by("number"):
            by_request.setdefault(rev.resale_id, []).append(rev)
    for r in issued:
        revisions = by_request.get(r.pk, [])
        for rev in revisions:
            current = rev.number == revisions[-1].number
            out.append(
                HomeDocument(
                    "resale",
                    r.doc_name if rev.number == 1 else f"Corrected certificate {rev.number}",
                    rev.issued_at,
                    reverse("resale_pdf", args=[r.pk]) + f"?certificate={rev.number}",
                    f"{r.doc_name} {r.number_label}",
                    reverse("resale_detail", args=[r.pk]),
                    note="" if current else "Superseded",
                )
            )
        if not revisions and r.issued_at is not None:  # issued before 0.107.0, no stored copy
            out.append(
                HomeDocument(
                    "resale",
                    "Resale certificate",
                    r.issued_at,
                    reverse("resale_pdf", args=[r.pk]),
                    f"Resale certificate {r.number_label}",
                    reverse("resale_detail", args=[r.pk]),
                )
            )
    return out


def _account_changes(v: View) -> list[HomeDocument]:
    from community.account_views import can_view_deed
    from community.models import AccountChangeRequest

    if not (
        policy.can(v.user, "account.approve_change") or policy.can(v.user, "account.request_change")
    ):
        return []
    changes = [
        c
        for c in v.scoped(AccountChangeRequest).filter(account__lot=v.lot).select_related("account")
        if can_view_deed(v.user, c)
    ]
    return [
        HomeDocument(
            "account",
            "Recorded deed",
            a.uploaded_at,
            reverse("account_change_deed", args=[c.pk, a.pk]),
            f"{c.get_action_display()} request",
            reverse("lot_detail", args=[v.lot.pk]) if v.staff else reverse("my_lot"),
            note=a.original_filename,
        )
        for c, a in _files(changes)
    ]


def _board_money(v: View) -> list[HomeDocument]:
    """The board's own files about the home's account (never an owner's view)."""
    if not v.staff:
        return []
    out = []
    from ledger.chargeback_views import FILE_PERMISSION

    if policy.can(v.user, "finance.view") and policy.can(v.user, FILE_PERMISSION):
        from ledger.models_adjustments import ChargeBack

        for cb, a in _files(list(ChargeBack.objects.for_user(v.user).filter(lot=v.lot))):
            out.append(
                HomeDocument(
                    "money",
                    a.label or a.original_filename,
                    a.uploaded_at,
                    reverse("chargeback_file", args=[cb.pk, a.pk]),
                    f"Charge-back #{cb.pk}",
                    reverse("chargeback_detail", args=[cb.pk]),
                )
            )
    return out


def _mail(v: View) -> list[HomeDocument]:
    """Paper mail letters to this home (the board and manager, ``mail.print``)."""
    if not (v.staff and policy.can(v.user, "mail.print")):
        return []
    from comms.models import Mailing

    rows = Mailing.objects.for_user(v.user).filter(only_lot_id=v.lot.pk).order_by("-created_at")
    return [
        HomeDocument(
            "mail",
            m.subject or f"Mailing #{m.pk}",
            m.created_at,
            reverse("paper_mail_detail", args=[m.pk]),
            f"Paper mail #{m.pk}",
            reverse("paper_mail_detail", args=[m.pk]),
        )
        for m in rows
    ]


SOURCES = (_library, _arc, _violations, _requests, _resale, _account_changes, _board_money, _mail)


def for_home(lot, user) -> list[tuple[str, str, list[HomeDocument]]]:
    """(group key, label, documents newest first) for each group with any,
    in ``GROUPS`` order. ``lot`` was fetched through the reader's scoped
    queryset."""
    # One's own home is the homeowner's view, the sole board member too (a
    # read, not a step: no D177 override; review SEC-004).
    staff = policy.can(user, "lot.view_all") and not conflicts.is_own(user, lot)
    view = View(user=user, lot=lot, staff=staff)
    rows: list[HomeDocument] = []
    for source in SOURCES:
        rows += source(view)
    out = []
    for key, label in GROUPS:
        group = sorted((r for r in rows if r.group == key), key=lambda r: r.at, reverse=True)
        if group:
            out.append((key, label, group))
    return out
