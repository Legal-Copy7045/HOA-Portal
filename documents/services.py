from __future__ import annotations

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from audit.services import record_event
from core import leftover_files
from core.policy import require
from core.scoping import system_access
from documents.models import (
    Category,
    Document,
    DocumentVersion,
    ScanResult,
    VersionScan,
    Visibility,
)
from documents.scanning import detail_of, scan
from documents.validation import UploadInfected, UploadRejected, safe_filename, take_upload


class DocumentError(ValueError):
    pass


class InfectedUpload(DocumentError):
    """The malware scanner flagged the file: nothing is stored, and it is audited."""

    recorded = None  # its audit event, when whoever raised it made one


def record_infected(document, *, actor, request=None):
    return record_event(
        "document.upload_blocked",
        actor=None if _is_system(actor) else actor,
        request=request,
        target=document,
        metadata={"reason": "malware"},
    )


# The flagged files of the request being served: (exception, actor, request) of each.
_flagged: ContextVar[list | None] = ContextVar("flagged_uploads", default=None)


def flagged(words: str, target, *, actor, request=None) -> InfectedUpload:
    """The refusal of a file the malware scan flagged, with its audit event made. When the
    caller's own transaction undoes that event, ``FlaggedUploadsMiddleware`` makes it again."""
    exc = InfectedUpload(words)
    exc.recorded = record_infected(target, actor=actor, request=request).pk
    if (waiting := _flagged.get()) is not None:
        waiting.append((exc, actor, request))
    return exc


class FlaggedUploadsMiddleware:
    """Once a form was handled, and whatever it undid is undone: every file flagged in it is
    on record, so no form has to see to that itself (SIR-002)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        waiting: list = []
        token = _flagged.set(waiting)
        try:
            return self.get_response(request)
        finally:
            _flagged.reset(token)
            for exc, actor, asked in waiting:
                note_infected(exc, actor=actor, request=asked)


def note_infected(exc: BaseException | None, *, actor, request=None) -> None:
    """Record a file flagged by the malware scan, once, also when the caller said so in its
    own words (``raise ... from``)."""
    while exc is not None and not isinstance(exc, InfectedUpload):
        exc = exc.__cause__
    if exc is not None and not _still_recorded(exc):
        exc.recorded = record_infected(None, actor=actor, request=request).pk


def _still_recorded(exc: InfectedUpload) -> bool:
    """Its own record was made (``flagged``) and not undone since."""
    from audit.models import AuditEvent

    return exc.recorded is not None and AuditEvent.objects.filter(pk=exc.recorded).exists()


@contextmanager
def keeps_infected(actor, request=None):
    """Around a caller's own ``transaction.atomic()`` that files a person's upload: the
    record of a flagged file is undone with the rest, so it is made again after (#635)."""
    try:
        yield
    except Exception as exc:
        note_infected(exc, actor=actor, request=request)
        raise


def _safe_name(name: str, ext: str) -> str:
    return safe_filename(name, ext)


def _store_version(
    document: Document,
    uploaded,
    *,
    actor,
    note: str = "",
    request=None,
    allowed: set[str] | None = None,
) -> DocumentVersion:
    try:
        uploaded, kind = take_upload(uploaded, allowed=allowed)
    except UploadInfected as exc:
        raise flagged(str(exc), document, actor=actor, request=request) from exc
    except UploadRejected as exc:
        raise DocumentError(str(exc)) from exc
    digest = hashlib.sha256()
    for chunk in uploaded.chunks():
        digest.update(chunk)
    uploaded.seek(0)
    outcome = scan(uploaded)
    result, scanner = outcome
    if result == ScanResult.INFECTED:
        words = "The file was flagged by the malware scanner and was not stored."
        raise flagged(words, document, actor=actor, request=request)
    with transaction.atomic(), system_access("store document version"):
        # One version at a time: whoever holds the document has seen its newest one.
        Document.objects.select_for_update(of=("self",)).filter(pk=document.pk).first()
        number = (
            DocumentVersion.objects.filter(document=document).aggregate(n=Max("number"))["n"] or 0
        ) + 1
        version = DocumentVersion(
            document=document,
            number=number,
            original_filename=_safe_name(uploaded.name, kind.ext),
            content_type=kind.content_type,
            size=uploaded.size,
            sha256=digest.hexdigest(),
            uploaded_by=None if _is_system(actor) else actor,
            note=note[:200],
        )
        version.file.save("upload", uploaded, save=False)
        leftover_files.stored(version.file)
        version.save()
        VersionScan.objects.create(
            version=version, result=result, scanner=scanner, detail=detail_of(outcome)
        )
        if result == ScanResult.ERROR:
            # The scanner did not answer (e.g. still loading after a restart):
            # try again shortly instead of waiting for someone to notice (D57).
            from documents import scan_queue

            scan_queue.queue_soon(scan_queue.VERSION, version.pk)
        Document.objects.unscoped("set current version").filter(pk=document.pk).update(
            current_version=version
        )
        record_event(
            "document.version_uploaded",
            actor=None if _is_system(actor) else actor,
            request=request,
            target=document,
            metadata={"version": number, "scan": result},
        )
    return version


def create_document(
    *,
    title: str,
    category: str,
    visibility: str,
    file,
    lot=None,
    folder=None,
    description: str = "",
    dated_on=None,
    actor,
    request=None,
) -> Document:
    committee = None
    if folder is not None:
        # A filed document takes its folder's visibility (and committee).
        _require_folder_writer(actor, folder)
        visibility, committee, lot = folder.visibility, folder.committee, None
    else:
        require(actor, "document.manage")
        if visibility == Visibility.COMMITTEE:
            raise DocumentError("Committee documents go in the committee's folder.")
    if visibility == Visibility.LOT and lot is None:
        raise DocumentError("Choose the home this document belongs to.")
    if visibility != Visibility.LOT:
        lot = None
    if not title.strip():
        raise DocumentError("A document needs a title.")
    try:
        with transaction.atomic():
            document = Document.objects.create(
                title=title.strip()[:200],
                category=category,
                visibility=visibility,
                lot=lot,
                folder=folder,
                committee=committee,
                description=description,
                dated_on=dated_on,
                created_by=None if _is_system(actor) else actor,
            )
            _store_version(document, file, actor=actor, request=request)
            record_event(
                "document.created",
                actor=None if _is_system(actor) else actor,
                request=request,
                target=document,
                metadata={"visibility": visibility, "category": category},
            )
    except InfectedUpload as exc:
        # Its audit record went with the document that was undone.
        note_infected(exc, actor=actor, request=request)
        raise
    document.refresh_from_db()
    return document


def add_version(document: Document, *, file, note: str = "", actor, request=None):
    if document.folder_id and document.committee_id:
        _require_folder_writer(actor, document.folder)
    else:
        require(actor, "document.manage")
    return _store_version(document, file, actor=actor, note=note, request=request)


def set_archived(document: Document, *, archived: bool, actor, request=None) -> Document:
    require(actor, "document.manage")
    with system_access("archive document"):
        Document.objects.filter(pk=document.pk).update(archived=archived)
    record_event(
        "document.archived" if archived else "document.restored",
        actor=actor,
        request=request,
        target=document,
    )
    document.archived = archived
    return document


def scan_allows_download(result: str | None) -> bool:
    """One rule for every stored file (document versions and attachments)."""
    if result is None or result in (ScanResult.INFECTED, ScanResult.ERROR):
        return False
    if settings.DOCUMENT_REQUIRE_CLEAN_SCAN:
        return result == ScanResult.CLEAN
    return True


def downloadable(version: DocumentVersion) -> bool:
    """The file may be sent: it passes the scan rule and has not been
    disposed of under the retention schedule (D72)."""
    if disposed(version):
        return False
    latest = version.scans.first()
    return scan_allows_download(latest.result if latest else None)


def disposed(version: DocumentVersion) -> bool:
    from documents.models import DocumentDisposal

    return DocumentDisposal.objects.filter(version_id=version.pk).exists()


def set_dated_on(document: Document, *, dated_on, actor, request=None) -> Document:
    """The document's own date, which "N years after the document date"
    retention counts from (D72)."""
    require(actor, "document.manage")
    Document.objects.unscoped("set document date").filter(pk=document.pk).update(dated_on=dated_on)
    document.dated_on = dated_on
    record_event(
        "document.dated",
        actor=actor,
        request=request,
        target=document,
        metadata={"dated_on": dated_on.isoformat() if dated_on else None},
    )
    return document


# The Declaration and Bylaws are filed as governing documents; the Rules and
# Regulations as rules and policies (community.docread.CATEGORY).
GOVERNING_CATEGORIES = ("governing", "policies")


def set_governing_details(
    document: Document, *, amended_through, recording_reference: str, actor, request=None
) -> Document:
    """A governing document's "amended through" date and recording reference
    (0.89.0): what the resale certificate lists for the Declaration, Bylaws
    and Rules and Regulations."""
    require(actor, "document.manage")
    if document.category not in GOVERNING_CATEGORIES:
        raise ValueError("Only governing documents have these details.")
    reference = " ".join((recording_reference or "").split())[:200]
    Document.objects.unscoped("set governing details").filter(pk=document.pk).update(
        amended_through=amended_through, recording_reference=reference
    )
    document.amended_through, document.recording_reference = amended_through, reference
    record_event(
        "document.governing_details",
        actor=actor,
        request=request,
        target=document,
        metadata={"document_id": document.pk},
    )
    return document


def version_for(user, document: Document):
    """The version this person downloads. D194 (security review C-3): a
    former owner who reaches a home's document only through their former
    period gets the newest version uploaded by the last day of that period,
    never one the board added for the next owner; everyone else the current
    version."""
    from core import policy

    if (
        document.visibility != Visibility.LOT
        or policy.can(user, "document.view_board")
        or document.current_version_id is None
    ):
        return document.current_version
    roles = policy.roles_for(user)
    if document.lot_id in roles.account_lot_ids:
        return document.current_version
    from documents.models import _former_document_periods

    created = timezone.localtime(document.created_at).date()
    ends = [
        until
        for lot_id, start, until in _former_document_periods(roles)
        if lot_id == document.lot_id and start <= created <= until
    ]
    if not ends:
        return None
    with system_access("former owner's version"):
        return (
            DocumentVersion.objects.filter(document=document, uploaded_at__date__lte=max(ends))
            .order_by("-number")
            .first()
        )


GOES_PERMISSION = "document.goes_with_home"


def _refuse_own_home(actor, lot, request=None) -> None:
    """D65 (security review B-4): nobody decides what passes with their own
    home (or a home they owned), audited and refused."""
    from core import conflicts

    conflicts.refuse(
        actor, lot, area="document", action="goes_with_home", request=request, error=DocumentError
    )


def may_set_goes_with_home(user, lot) -> bool:
    """Whether the page offers the control: a board member, not on their own
    home (the manager sees the state read-only)."""
    from core import conflicts, policy

    return policy.can(user, GOES_PERMISSION) and not conflicts.own_matter(user, lot)


def _write_goes(document: Document, value: bool, *, actor, request) -> None:
    Document.objects.unscoped("document goes with the home").filter(pk=document.pk).update(
        transfers_with_lot=value
    )
    document.transfers_with_lot = value
    record_event(
        "document.transfers_with_lot_set",
        actor=actor,
        request=request,
        target=document,
        metadata={"document_id": document.pk, "lot_id": document.lot_id, "on": value},
    )


def set_transfers_with_lot(document: Document, *, value: bool, actor, request=None) -> Document:
    """D194: mark a home's document as going with the home (the next owner
    sees it) or as the owners' of its period only. A board decision
    (``document.goes_with_home``, reviewer Q3), never on one's own home
    (D65); audited with ids only."""
    require(actor, GOES_PERMISSION)
    if document.visibility != Visibility.LOT:
        raise DocumentError("Only a document for one home can go with the home.")
    _refuse_own_home(actor, document.lot, request)
    value = bool(value)
    with transaction.atomic():
        locked = Document.objects.unscoped("document goes with the home").select_for_update()
        current = locked.get(pk=document.pk).transfers_with_lot
        if current != value:
            _write_goes(document, value, actor=actor, request=request)
        document.transfers_with_lot = value
    return document


def home_documents(lot, user) -> list[Document]:
    """D194 (the reviewer's follow-up): a home's own documents, for the board
    at a sale (Transfer to new owner, a transfer request) to choose which go
    to the new owner. Read through the person's scoping; none without the
    board permission or on one's own home."""
    if not may_set_goes_with_home(user, lot):
        return []
    return list(
        Document.objects.for_user(user)
        .filter(visibility=Visibility.LOT, lot_id=lot.pk, archived=False)
        .order_by("-created_at", "pk")
    )


def set_home_documents(lot, *, shown_ids, going_ids, actor, request=None) -> int:
    """Set "Goes with the home" on the home's documents the page showed
    (``shown_ids``, security review B-5): checked (in ``going_ids``) or not.
    One transaction with the rows locked; a document added or changed
    elsewhere since the page was drawn is left alone unless it was shown.
    Each change is audited as on the document's page. Returns how many
    changed."""
    require(actor, GOES_PERMISSION)
    _refuse_own_home(actor, lot, request)

    def ids(values) -> set[int]:
        return {int(i) for i in values if str(i).isdigit()}

    shown, going = ids(shown_ids), ids(going_ids) & ids(shown_ids)
    allowed = {d.pk for d in home_documents(lot, actor)}
    changed = 0
    with transaction.atomic():
        rows = (
            Document.objects.unscoped("home documents at a sale")
            .select_for_update()
            .filter(pk__in=shown & allowed, visibility=Visibility.LOT, lot_id=lot.pk)
            .order_by("pk")
        )
        for document in rows:
            want = document.pk in going
            if document.transfers_with_lot != want:
                _write_goes(document, want, actor=actor, request=request)
                changed += 1
    return changed


# --- Folders and search (Milestone 3) --------------------------------------------------

from documents.models import Folder  # noqa: E402


def _require_folder_writer(actor, folder: Folder) -> None:
    """Board and manager file anywhere; a committee's members file in its folder."""
    from core.policy import SYSTEM, can

    if actor is SYSTEM or can(actor, "document.manage"):
        return
    if folder.committee_id:
        from governance.services import require_committee_member

        require_committee_member(actor, folder.committee)
        return
    require(actor, "document.manage")


def create_folder(
    *, name: str, visibility: str, parent=None, committee=None, actor, request=None
) -> Folder:
    require(actor, "document.manage")
    name = " ".join((name or "").split())[:120]
    if not name:
        raise DocumentError("A folder needs a name.")
    if visibility not in (Visibility.OWNERS, Visibility.BOARD, Visibility.COMMITTEE):
        raise DocumentError("Choose who can see this folder (there are no public folders).")
    if (visibility == Visibility.COMMITTEE) != (committee is not None):
        raise DocumentError("Committee folders need a committee, and only they have one.")
    if parent is not None and parent.visibility != visibility:
        raise DocumentError("A subfolder must have the same visibility as its parent.")
    try:
        with transaction.atomic():
            folder = Folder.objects.create(
                name=name,
                parent=parent,
                visibility=visibility,
                committee=committee,
                created_by=None if _is_system(actor) else actor,
            )
    except IntegrityError as exc:
        raise DocumentError("A folder with that name already exists here.") from exc
    record_event(
        "document.folder_created",
        actor=None if _is_system(actor) else actor,
        request=request,
        target=folder,
        metadata={"visibility": visibility},
    )
    return folder


def _is_system(actor) -> bool:
    from core.policy import SYSTEM

    return actor is SYSTEM


def committee_folder(committee, *, actor) -> Folder:
    """The committee's folder, created with the committee's name on first use."""
    from core.policy import SYSTEM

    existing = Folder.objects.filter(committee=committee, parent__isnull=True).first()
    if existing:
        return existing
    return create_folder(
        name=f"{committee.name} committee",
        visibility=Visibility.COMMITTEE,
        committee=committee,
        actor=SYSTEM,  # structural: every committee has one
    )


def committee_documents(user, committee):
    return (
        Document.objects.for_user(user)
        .filter(committee=committee, archived=False)
        .select_related("current_version")
    )


def move_document(document: Document, folder: Folder | None, *, actor, request=None) -> Document:
    """File a document in a folder (it takes the folder's visibility) or take it
    out of folders. Lot documents stay unfiled."""
    require(actor, "document.manage")
    if document.visibility == Visibility.LOT:
        raise DocumentError("Documents for one home are not filed in folders.")
    if folder is not None and folder.visibility != Visibility.BOARD:
        from governance.models import CertifiedMinutes

        if CertifiedMinutes.objects.filter(document=document).exists():
            raise DocumentError(
                "A certified copy of minutes stays board only: file it in a board folder. The "
                "board gives a copy to whoever needs one."
            )
    fields = {"folder": folder}
    if folder is not None:
        fields.update(visibility=folder.visibility, committee=folder.committee)
    elif document.visibility == Visibility.COMMITTEE:
        raise DocumentError("Committee documents stay in a committee folder.")
    Document.objects.unscoped("move document").filter(pk=document.pk).update(**fields)
    for key, value in fields.items():
        setattr(document, key, value)
    record_event(
        "document.moved",
        actor=actor,
        request=request,
        target=document,
        metadata={"folder_id": folder.pk if folder else None, "visibility": document.visibility},
    )
    return document


def folders_for(user):
    """Folders whose documents this person may see."""
    from core import policy

    if policy.can(user, "lot.view_all"):
        return Folder.objects.all()
    roles = policy.roles_for(user)
    from django.db.models import Q

    return Folder.objects.filter(
        Q(visibility=Visibility.OWNERS)
        | Q(visibility=Visibility.COMMITTEE, committee_id__in=roles.committee_ids)
    )


def search_documents(queryset, q: str):
    """Title, description, category label or folder name contains ``q``."""
    from django.db.models import Q

    q = " ".join((q or "").split())[:100]
    if not q:
        return queryset
    categories = [v for v, label in Category.choices if q.lower() in label.lower()]
    return queryset.filter(
        Q(title__icontains=q)
        | Q(description__icontains=q)
        | Q(folder__name__icontains=q)
        | Q(category__in=categories)
    )


def scan_summary(days: int = 7) -> dict:
    """Malware scanning at a glance for System status (counts only, no file
    names or owners): scans in the last ``days`` by result, and files whose
    latest result does not allow a download yet (waiting for a rescan)."""
    import datetime

    from django.db.models import Count, OuterRef, Subquery
    from django.utils import timezone

    from documents.models import Attachment, AttachmentScan, DocumentVersion

    since = timezone.now() - datetime.timedelta(days=days)
    counts = dict.fromkeys(ScanResult.values, 0)
    with system_access("scan summary counts"):
        for model, field in ((VersionScan, "scanned_at"), (AttachmentScan, "scanned_at")):
            rows = (
                model.objects.filter(**{f"{field}__gte": since})
                .values("result")
                .annotate(n=Count("id"))
            )
            for row in rows:
                counts[row["result"]] = counts.get(row["result"], 0) + row["n"]
        # A new attachment's first scan is on the attachment itself.
        for row in (
            Attachment.objects.filter(uploaded_at__gte=since)
            .values("scan_result")
            .annotate(n=Count("id"))
        ):
            counts[row["scan_result"]] = counts.get(row["scan_result"], 0) + row["n"]

        blocked = [ScanResult.ERROR, ScanResult.UNSCANNED]
        latest_version = VersionScan.objects.filter(version=OuterRef("pk")).values("result")[:1]
        waiting_versions = (
            DocumentVersion.objects.annotate(latest=Subquery(latest_version))
            .filter(latest__in=blocked)
            .count()
        )
        latest_attachment = AttachmentScan.objects.filter(attachment=OuterRef("pk")).values(
            "result"
        )[:1]
        waiting_attachments = (
            Attachment.objects.annotate(latest=Subquery(latest_attachment))
            .filter(_waiting_q(blocked))
            .count()
        )
    return {
        "days": days,
        "scanned": sum(counts.values()),
        "clean": counts.get(ScanResult.CLEAN, 0),
        "infected": counts.get(ScanResult.INFECTED, 0),
        "errors": counts.get(ScanResult.ERROR, 0),
        "waiting": waiting_versions + waiting_attachments,
    }


def _waiting_q(blocked):
    """An attachment is waiting when its newest rescan, or (with none) its
    first scan, does not allow a download."""
    from django.db.models import Q

    return Q(latest__in=blocked) | Q(latest__isnull=True, scan_result__in=blocked)


# --- Electronic signatures (D121) -----------------------------------------------------


def send_standing_acknowledgements(seat) -> int:
    """For community.services when a board seat is recorded: send the
    standing acknowledgements to the new board member (never fails the seat:
    the daily sweep tries again)."""
    import logging

    from core.features import enabled
    from documents import esign

    if not enabled("esign"):
        return 0
    try:
        return esign.send_standing_for_seat(seat)
    except Exception:
        logging.getLogger(__name__).exception(
            "esign.standing_failed", extra={"seat_id": getattr(seat, "pk", None)}
        )
        return 0


def insurance_lapse_letter() -> dict | None:
    """D205 (§ 5312(c)): the draft letter to every owner while required
    insurance has lapsed, as Paper mail prefill ({"subject", "body"}), or
    None when nothing has lapsed. The board checks and changes it before
    anything is printed; nothing is sent by itself."""
    from documents import insurance

    chk = insurance.check()
    if not chk.lapsed:
        return None
    subject, body = insurance.lapse_letter(chk.lapsed)
    return {"subject": subject, "body": body}


def record_insurance_lapse_mailing(mailing_id: int, *, actor, request=None) -> int:
    """D205 (§ 5312(c)): the Paper mail mailing just prepared from the
    lapse letter carries the notice for each coverage lapsed now; the task
    closes once it is marked mailed. Returns the rows recorded."""
    from documents import insurance
    from documents.models import InsuranceLapseNotice

    require(actor, "mail.print")
    chk = insurance.check()
    made = 0
    with transaction.atomic():
        for coverage, lapsed_on in chk.lapsed:
            _row, created = InsuranceLapseNotice.objects.get_or_create(
                coverage=coverage,
                lapsed_on=lapsed_on,
                mailing_id=mailing_id,
                defaults={"recorded_by": actor},
            )
            made += int(created)
        if made:
            record_event(
                "renewals.lapse_notice_prepared",
                actor=actor,
                request=request,
                metadata={"mailing_id": mailing_id, "coverages": made},
            )
    return made
