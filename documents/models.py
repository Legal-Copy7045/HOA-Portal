"""Document library (CLAUDE.md "File uploads").

A ``Document`` is the catalogue entry (title, category, who may see it).
Each upload is a ``DocumentVersion``: append-only, stored under a random key,
never overwritten. The document points at its current version; owners see
only that, the board sees every version. Malware-scan results are their own
append-only rows.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class Category(models.TextChoices):
    GOVERNING = "governing", "Governing documents"
    POLICIES = "policies", "Rules and policies"
    MINUTES = "minutes", "Meeting minutes"
    FINANCIAL = "financial", "Financial"
    FORMS = "forms", "Forms"
    ARC = "arc", "Architectural guidelines"
    LOT = "lot", "About one home"
    # D72: the association's insurance policies and certificates, and its
    # contracts (each has its own retention rule).
    INSURANCE = "insurance", "Insurance"
    CONTRACTS = "contracts", "Contracts"
    OTHER = "other", "Other"


class Visibility(models.TextChoices):
    OWNERS = "owners", "All owners"
    BOARD = "board", "Board, manager and auditor only"
    LOT = "lot", "Owners of one home only"
    COMMITTEE = "committee", "One committee (and the board)"


class Folder(models.Model):
    """A board-managed folder. Its visibility applies to every document filed
    in it (owners, board only, or one committee). No public folders."""

    name = models.CharField(max_length=120)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    visibility = models.CharField(
        max_length=10,
        choices=[(v, label) for v, label in Visibility.choices if v != "lot"],
        default=Visibility.OWNERS,
    )
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(visibility="committee") & models.Q(committee__isnull=False))
                | (~models.Q(visibility="committee") & models.Q(committee__isnull=True)),
                name="folder_committee_matches_visibility",
            ),
            models.UniqueConstraint(fields=["parent", "name"], name="folder_unique_name"),
        ]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Folders are kept; move documents instead.")


class DocumentQuerySet(ScopedQuerySet):
    def for_user(self, user, *, own_matters: bool = False):
        """``own_matters``: also what is withheld from this member as their own matter
        (papers of a private agenda item, minutes), for a packet they make for the others;
        never for what they are shown."""
        from core import policy

        if not policy.can(user, "document.view_owner"):
            return self._clone().unscoped("no access").none()
        scoped = super().for_user(user)
        if policy.can(user, "document.view_board"):
            if not policy.can(user, "meeting.view_executive"):
                # The auditor reads board documents but never an executive
                # session's minutes or packets (owner 2026-12-08).
                # 0.90.0 review C-1: nor a recused member's packet copy.
                for hidden in (executive_session_document_ids(), recused_copy_document_ids(user)):
                    scoped = scoped.exclude(pk__in=hidden).exclude(pk__in=signed_copies(hidden))
            else:
                # The board and the manager read the full board packet, not
                # the auditor's copy of it (0.85.0 review).
                # D197: a member recused from an item reads their own copy,
                # never the full packet of that meeting; nobody else reads
                # a member's copy.
                for hidden in (
                    auditor_packet_document_ids(),
                    recused_copy_document_ids(user),
                    packets_with_recused_copy_document_ids(user),
                    *(
                        ()
                        if own_matters
                        else (withheld_minutes_document_ids(user), own_item_document_ids(user))
                    ),
                ):
                    if hidden == set():
                        continue
                    scoped = scoped.exclude(pk__in=hidden).exclude(pk__in=signed_copies(hidden))
        return scoped


def signed_copies(hidden):
    """The signed copies of documents this reader may not open, as a
    subquery (CodeRabbit sweep): a completed signing files a new library
    document, which keeps its source's per-member restrictions (withheld
    minutes, a recused member's packet, an executive session's papers)."""
    from documents.esign_models import SignedDocument

    return SignedDocument.objects.filter(envelope__document_id__in=hidden).values("document_id")


def executive_session_document_ids() -> list[int]:
    """The library documents that belong to an executive session: an
    executive meeting's minutes and packets, the "Executive session
    minutes" filed when an open meeting with private items is published,
    and documents attached only to private agenda items (board only, D124;
    0.85.0 review M1). A document also attached to a public item, or one
    every owner may read, stays."""
    from core.scoping import system_access
    from governance.models import Meeting, MeetingKind, MeetingPacket
    from governance.models_agenda import AgendaItem, AgendaState, MeetingPublication

    with system_access("executive session documents"):
        minutes = Meeting.objects.filter(
            kind=MeetingKind.EXECUTIVE, minutes_document__isnull=False
        ).values_list("minutes_document_id", flat=True)
        packets = MeetingPacket.objects.filter(meeting__kind=MeetingKind.EXECUTIVE).values_list(
            "document_id", flat=True
        )
        private_minutes = MeetingPublication.objects.filter(
            private_document__isnull=False
        ).values_list("private_document_id", flat=True)
        links = AgendaItem.documents.through.objects
        public = links.filter(agendaitem__private=False).exclude(
            agendaitem__state=AgendaState.WITHDRAWN
        )
        private_only = (
            links.filter(agendaitem__private=True)
            .exclude(document_id__in=public.values("document_id"))
            .exclude(document__visibility=Visibility.OWNERS)
            .values_list("document_id", flat=True)
        )
        # A board packet of an open meeting with executive-session content:
        # the auditor gets its copy without it instead (0.85.0 review).
        full_packets = MeetingPacket.objects.filter(
            variant="board",
            meeting__in=MeetingPacket.objects.filter(variant="auditor").values("meeting"),
        ).values_list("document_id", flat=True)
        # A recused member's own packet copy (D197): only that member reads
        # it (0.90.0 review C-1); the board and manager branch leaves it out
        # by member, everyone else through this list.
        recused = MeetingPacket.objects.filter(variant="recused").values_list(
            "document_id", flat=True
        )
        # The executive part of live minutes filed as the next meeting's
        # draft (0.90.0 review C-2).
        from governance.models import LiveMinutes

        live_private = LiveMinutes.objects.filter(private_document__isnull=False).values_list(
            "private_document_id", flat=True
        )
        # D-VOTE-RECORD: the PDF record of an executive-session decision.
        from governance.models_agenda import BoardDecisionRecord

        vote_records = BoardDecisionRecord.objects.filter(
            result__decision__item__private=True
        ).values_list("document_id", flat=True)
        return sorted(
            {
                *minutes,
                *packets,
                *private_minutes,
                *private_only,
                *full_packets,
                *recused,
                *live_private,
                *vote_records,
            }
        )


def auditor_packet_document_ids():
    """The board packets' copies without the executive session (for people
    without meeting.view_executive): left out for the board and the manager,
    who read the full packet. A subquery (no scoped model), so the library's
    own query carries it and a page reads no extra row (query budget)."""
    from governance.models import MeetingPacket

    return MeetingPacket.objects.filter(variant="auditor").values("document_id")


def recused_copy_document_ids(user):
    """Board packet copies made for another recused member (D197). A
    subquery, so the library's query carries it (query budget)."""
    from governance.models import MeetingPacket

    return (
        MeetingPacket.objects.filter(variant="recused")
        .exclude(member_id=getattr(user, "pk", None))
        .values("document_id")
    )


def withheld_minutes_document_ids(user):
    """Board-only minutes withheld from a member recused from an item of
    that meeting (0.118 review BUG-003). A subquery."""
    from governance.minutes_withheld import withheld_document_ids

    return withheld_document_ids(user)


def own_item_document_ids(user) -> set[int]:
    """Board-only documents of a private agenda item that is this member's own matter (#606)."""
    from governance.minutes_withheld import own_item_document_ids as ids

    return ids(user)


def packets_with_recused_copy_document_ids(user):
    """The full board packets (and the auditor's copies) of meetings where
    this person has their own recused copy (D197). None for the sole board member, who reads
    all (D177)."""
    from core import sole_board
    from governance.models import MeetingPacket

    if sole_board.applies(user):
        return MeetingPacket.objects.none().values("document_id")
    mine = MeetingPacket.objects.filter(variant="recused", member_id=getattr(user, "pk", None))
    return MeetingPacket.objects.filter(
        variant__in=["board", "auditor"], meeting_id__in=mine.values("meeting_id")
    ).values("document_id")


class Document(ScopedModel):
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=16, choices=Category.choices)
    visibility = models.CharField(
        max_length=10, choices=Visibility.choices, default=Visibility.OWNERS
    )
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    folder = models.ForeignKey(
        Folder, null=True, blank=True, on_delete=models.PROTECT, related_name="documents"
    )
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    description = models.TextField(blank=True)
    # The document's own date (a statement's period end, a contract's signing
    # date): what "N years after the document date" counts from (D72). Blank
    # means the day it was added to the library.
    dated_on = models.DateField(null=True, blank=True)
    # A governing document (the Declaration, Bylaws, Rules and Regulations):
    # the last amendment it includes and where it is recorded (0.89.0; the
    # resale certificate lists both, 68 Pa.C.S. § 5407(a)).
    amended_through = models.DateField(null=True, blank=True)
    recording_reference = models.CharField(max_length=200, blank=True)
    current_version = models.ForeignKey(
        "DocumentVersion", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    archived = models.BooleanField(default=False)
    # D194 (owner 2026-12-09, "Seller-only + goes with home"): a document for
    # one home is seen by the owners of that home in the period it was added,
    # unless the board marks it as going with the home (a survey, a permit, a
    # recorded easement): then every current owner of the home sees it.
    transfers_with_lot = models.BooleanField(default=False)
    # Empty only for a document the system filed (``ledger.books.filing``).
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = DocumentQuerySet.as_manager()

    class Meta:
        ordering = ["category", "title"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(visibility="lot") & models.Q(lot__isnull=False))
                | (~models.Q(visibility="lot") & models.Q(lot__isnull=True)),
                name="document_lot_matches_visibility",
            ),
            models.CheckConstraint(
                condition=(models.Q(visibility="committee") & models.Q(committee__isnull=False))
                | (~models.Q(visibility="committee") & models.Q(committee__isnull=True)),
                name="document_committee_matches_visibility",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners: current owner-wide documents, documents for lots on their
        account, and documents of committees they sit on.

        D194 (owner 2026-12-09): a home's document is scoped by ownership era.
        Each owner sees the ones added on or after their own access to the
        home began. A former owner keeps the ones added in their own period,
        up to and including the later of the day their ownership ended and
        the day the sale was recorded (reviewer Q1: the sale day and a
        back-dated transfer; both sides see an overlap). Read-only, as owners'
        access to documents always is. One marked "goes with the home"
        (``transfers_with_lot``) is seen by every current owner of the home,
        whenever it was added; never by a former owner for that reason. Only
        here: ``core.scoping.owner_era_q`` is unchanged for other records."""
        era = models.Q(pk__in=[])
        for lot_id, since in roles.lot_since.items():
            era |= models.Q(lot_id=lot_id, created_at__date__gte=since)
        for lot_id, start, until in _former_document_periods(roles):
            era |= models.Q(lot_id=lot_id, created_at__date__gte=start, created_at__date__lte=until)
        visible = (
            models.Q(visibility=Visibility.OWNERS)
            | (
                models.Q(visibility=Visibility.LOT)
                & (era | models.Q(transfers_with_lot=True, lot_id__in=roles.account_lot_ids))
            )
            | models.Q(visibility=Visibility.COMMITTEE, committee_id__in=roles.committee_ids)
        )
        return queryset.filter(visible, archived=False, current_version__isnull=False)

    def delete(self, *args, **kwargs):
        raise PermissionError("Documents are archived, never deleted.")


def _storage_key(instance, filename):
    return f"documents/{uuid.uuid4().hex}"


class DocumentVersion(AppendOnlyModel):
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    file = models.FileField(upload_to=_storage_key, max_length=200)
    original_filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    # Empty only for a version the system filed (owner 2026-12-12: each
    # closed month's financial statements, ``ledger.books.filing``).
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "number"], name="document_version_number_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.document_id} v{self.number}"


class ScanResult(models.TextChoices):
    CLEAN = "clean", "Clean"
    INFECTED = "infected", "Infected"
    UNSCANNED = "unscanned", "Not scanned (no scanner configured)"
    ERROR = "error", "Scanner error"


class VersionScan(AppendOnlyModel):
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name="scans")
    result = models.CharField(max_length=16, choices=ScanResult.choices)
    scanner = models.CharField(max_length=50)
    scanned_at = models.DateTimeField(default=timezone.now)
    # Why the scan gave no answer (documents.scanning: unreachable, timeout,
    # bad_reply, not_configured); empty for a clean or infected result (D57).
    detail = models.CharField(max_length=20, blank=True, default="", db_default="")

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"scan {self.result}"


def _attachment_key(instance, filename):
    return f"attachments/{uuid.uuid4().hex}"


class Attachment(AppendOnlyModel):
    """A file attached to a workflow object (ARC plans, violation photos,
    invoices). Never changed or removed: every submitted version is kept.
    Access is always decided by the owning object's scoped lookup."""

    owner_type = models.CharField(max_length=50)
    owner_id = models.CharField(max_length=32)
    file = models.FileField(upload_to=_attachment_key, max_length=200)
    original_filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    scan_result = models.CharField(max_length=16, choices=ScanResult.choices)
    # Why the first scan gave no answer (see VersionScan.detail).
    scan_detail = models.CharField(max_length=20, blank=True, default="", db_default="")
    label = models.CharField(max_length=200, blank=True)
    # Empty only for a file no signed-in person added (2026-12-18): a photo of
    # a signed amendment ballot sent through its QR page, or an emailed scan
    # the Inbox reader kept with that ballot (governance.amendment_paper).
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["uploaded_at", "id"]
        indexes = [models.Index(fields=["owner_type", "owner_id"])]

    def __str__(self) -> str:
        return self.original_filename


class AttachmentScan(AppendOnlyModel):
    """A later scan of an attachment (rescan after signatures update). The
    newest row wins over ``Attachment.scan_result``; nothing is ever edited."""

    attachment = models.ForeignKey(Attachment, on_delete=models.PROTECT, related_name="scans")
    result = models.CharField(max_length=16, choices=ScanResult.choices)
    scanner = models.CharField(max_length=50)
    scanned_at = models.DateTimeField(default=timezone.now)
    detail = models.CharField(max_length=20, blank=True, default="", db_default="")

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"scan {self.result}"


# --- Renewals and records retention (D72) -----------------------------------------------
# Kept with the document library: each policy, certificate and contract term
# points at its document (a library version), and retention works on versions.

# --- Electronic signatures (D121) -------------------------------------------------------
# Envelopes, signer slots, signature events and signed documents are
# append-only; the signed PDF is filed in this library.
from documents.add_models import *  # noqa: E402, F403
from documents.board_letter_models import *  # noqa: E402, F403
from documents.esign_models import *  # noqa: E402, F403
from documents.esign_place_models import *  # noqa: E402, F403
from documents.mail_attachment_models import *  # noqa: E402, F403
from documents.renewal_models import *  # noqa: E402, F403

# --- Documents shared with a records request (owner 2026-12-08, 0.88.0) --------------


class RecordsRequestDocument(AppendOnlyModel):
    """A portal document the board or the manager shared with a records
    request (68 Pa.C.S. § 5316): the requester sees it on their request and
    in the fulfilled email. Only documents the requester may already open
    (``Document.objects.for_user``) are offered; nothing here widens who may
    open a document. Append-only: a link taken back is a new "removed" row;
    the current set is each document's latest row (``governance.services``)."""

    LINKED, REMOVED = "linked", "removed"
    ACTIONS = ((LINKED, "Shared"), (REMOVED, "Taken back"))

    records_request = models.ForeignKey(
        "governance.RecordsRequest", on_delete=models.PROTECT, related_name="+"
    )
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=8, choices=ACTIONS)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"Records request #{self.records_request_id}: document #{self.document_id}"


def _former_document_periods(roles) -> list[tuple]:
    """(lot id, start, last day) of each former period for home documents
    (reviewer Q1): the last day is the later of the ownership's end date and
    the day that end was recorded (its first history row with that end date,
    in the community's time zone). One query, and none without a former
    period."""
    if not roles.former_periods or roles.person_id is None:
        return []
    from django.db.models import Min

    from community.models import Ownership
    from core.scoping import system_access

    with system_access("home documents: when a sale was recorded"):
        recorded = {
            (row["lot_id"], row["start_date"], row["end_date"]): row["at"]
            for row in Ownership.history.filter(person_id=roles.person_id, end_date__isnull=False)
            .values("lot_id", "start_date", "end_date")
            .annotate(at=Min("history_date"))
        }
    out = []
    for lot_id, start, end in roles.former_periods:
        at = recorded.get((lot_id, start, end))
        until = max(end, timezone.localtime(at).date()) if at is not None else end
        out.append((lot_id, start, until))
    return out
