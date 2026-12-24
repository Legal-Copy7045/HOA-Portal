"""Supporting documents of a vote, an election or a survey (D120).

While the subject is a draft (an election: while it takes nominations) the
board adds documents: a library document the owners may see (its *current
version* is pinned when voting opens), or a PDF uploaded for it (PDF only,
at most ``MAX_BYTES``, through the normal upload path: content check,
malware scan, private storage). When voting opens the set is frozen
(``freeze``): one append-only ``VoteDocumentFreeze`` with a SHA-256 over
the files' checksums and versions, and one ``FrozenVoteDocument`` per file,
pinned to the exact version or upload. Nothing can be added or removed
afterwards, and a later version of a library document changes nothing
voters saw: the page serves the pinned version. Pinned library versions are
never disposed of by records retention (D109).

Who sees what: the subject's own page rules (``vote.view``, a survey's
audience); a library document only for someone who may see it in the
library (``Document.objects.for_user``); the working list (before opening)
only for whoever manages the subject. Announcement emails list the
documents by title with a link to the subject's page; nothing is attached
(the files stay behind the sign-in).
"""

from __future__ import annotations

import contextlib
import hashlib

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import Http404
from django.urls import reverse

from audit import actions as audit_actions
from audit.services import record_event
from core import policy
from core.leftover_files import removed_on_failure
from core.scoping import system_access
from governance.models import (
    Election,
    ElectionState,
    FrozenVoteDocument,
    Survey,
    SurveyStatus,
    Vote,
    VoteDocument,
    VoteDocumentFreeze,
    VoteStatus,
)

for _name, _text, _fields in [
    ("vote.document_added", "Document added to a vote, election or survey", ("kind", "source")),
    ("vote.document_removed", "Document removed from a draft vote", ("kind",)),
    (
        "vote.documents_frozen",
        "Documents of a vote, election or survey frozen when it opened",
        ("kind", "count", "sha256"),
    ),
]:
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))

MAX_BYTES = 10 * 1024 * 1024
MAX_DOCUMENTS = 12
UPLOAD_LABEL = "Vote document"
MODELS = {"vote": Vote, "election": Election, "survey": Survey}
PAGES = {"vote": "vote_detail", "election": "election_detail", "survey": "survey_detail"}


class VoteDocumentError(ValueError):
    pass


def kind_of(target) -> str:
    for kind, model in MODELS.items():
        if isinstance(target, model):
            return kind
    raise ValueError("not a vote, election or survey")


def manage_permission(kind: str) -> str:
    return "survey.manage" if kind == "survey" else "vote.manage"


def can_manage(target, user) -> bool:
    return policy.can(user, manage_permission(kind_of(target)))


def is_draft(target) -> bool:
    if isinstance(target, Vote):
        return target.status == VoteStatus.DRAFT
    if isinstance(target, Election):
        return target.state == ElectionState.NOMINATIONS
    return target.status == SurveyStatus.DRAFT


def frozen(target) -> VoteDocumentFreeze | None:
    return VoteDocumentFreeze.objects.filter(
        subject_kind=kind_of(target), subject_id=target.pk
    ).first()


def _working(target):
    return VoteDocument.objects.filter(subject_kind=kind_of(target), subject_id=target.pk)


def _refuse_unless_editable(target, actor) -> None:
    policy.require(actor, manage_permission(kind_of(target)))
    if not is_draft(target) or frozen(target) is not None:
        raise VoteDocumentError(
            "Voting has opened: the documents voters see are fixed and cannot be changed."
        )
    if _working(target).count() >= MAX_DOCUMENTS:
        raise VoteDocumentError(f"At most {MAX_DOCUMENTS} documents.")


def _hold_draft(target) -> None:
    """Inside a transaction: lock the subject's row, as opening the voting does, and
    check it is still a draft, so the list never changes once its documents are fixed."""
    stored = type(target)._default_manager.select_for_update().get(pk=target.pk)
    if not is_draft(stored) or frozen(stored) is not None:
        raise VoteDocumentError(
            "Voting has opened: the documents voters see are fixed and cannot be changed."
        )


def add_library(target, *, document, actor, request=None) -> VoteDocument:
    """Link a library document every owner may see (never a board-only,
    committee or one home's document)."""
    from documents.models import Visibility

    _refuse_unless_editable(target, actor)
    if document.visibility != Visibility.OWNERS or document.archived:
        raise VoteDocumentError("Choose a library document that every owner can see.")
    if document.current_version_id is None:
        raise VoteDocumentError("That document has no file yet.")
    if _working(target).filter(document=document).exists():
        raise VoteDocumentError("That document is already listed.")
    with transaction.atomic():
        _hold_draft(target)
        vd = VoteDocument.objects.create(
            subject_kind=kind_of(target),
            subject_id=target.pk,
            title=document.title[:200],
            document=document,
            added_by=actor,
        )
        record_event(
            "vote.document_added",
            actor=actor,
            request=request,
            target=target,
            metadata={"kind": kind_of(target), "source": "library"},
        )
    return vd


def add_upload(target, *, upload, title: str, actor, request=None) -> VoteDocument:
    """Upload a PDF for this subject: PDF only, size-capped, scanned and
    stored privately like every other upload (documents.attachments)."""
    from documents import attachments
    from documents.services import DocumentError

    _refuse_unless_editable(target, actor)
    if upload is None:
        raise VoteDocumentError("Choose a PDF file.")
    if upload.size > MAX_BYTES:
        raise VoteDocumentError(f"A vote document may be at most {MAX_BYTES // (1024 * 1024)} MB.")
    title = " ".join((title or "").split())[:200] or upload.name[:200]
    try:
        # An upload refused because voting opened meanwhile leaves no file behind.
        with removed_on_failure() as written, transaction.atomic():
            transaction.on_commit(written.clear)
            attachment = attachments.attach(
                target, upload, actor=actor, label=UPLOAD_LABEL, allowed={"pdf"}, request=request
            )
            written.append(attachment.file)
            _hold_draft(target)  # after the upload's checks: they can take a while
            vd = VoteDocument.objects.create(
                subject_kind=kind_of(target),
                subject_id=target.pk,
                title=title,
                attachment=attachment,
                added_by=actor,
            )
            record_event(
                "vote.document_added",
                actor=actor,
                request=request,
                target=target,
                metadata={"kind": kind_of(target), "source": "upload"},
            )
    except DocumentError as exc:
        raise VoteDocumentError(str(exc)) from exc
    return vd


def remove(target, vd: VoteDocument, *, actor, request=None) -> None:
    """Take a document off the draft's working list (an upload's file stays
    stored with the subject, unlisted; attachments are append-only)."""
    policy.require(actor, manage_permission(kind_of(target)))
    if not is_draft(target) or frozen(target) is not None:
        raise VoteDocumentError("Voting has opened: the documents cannot be changed.")
    if vd.subject_kind != kind_of(target) or vd.subject_id != target.pk:
        raise Http404
    with transaction.atomic():
        _hold_draft(target)
        vd.delete()
        record_event(
            "vote.document_removed",
            actor=actor,
            request=request,
            target=target,
            metadata={"kind": kind_of(target)},
        )


def manifest_hash(rows: list[tuple]) -> str:
    lines = [f"{pos}|{source}|{ref}|{sha}" for pos, source, ref, sha in rows]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


@contextlib.contextmanager
def opened_whole(row):
    """One transaction for opening a vote, election or survey. When it is refused halfway the
    object goes back to what the database has: the page shown with the refusal must not read
    as if voting were open (#558)."""
    try:
        with transaction.atomic():
            yield
    except Exception:
        row.refresh_from_db()
        raise


def freeze(target) -> VoteDocumentFreeze | None:
    """Fix the document set when voting opens (called inside the opening
    services). Library documents are pinned to their current version, which
    records retention can't remove meanwhile; one it already removed stops
    the opening. Idempotent; returns None when there are no documents."""
    with transaction.atomic():
        return _freeze(target)


def _freeze(target) -> VoteDocumentFreeze | None:
    from documents import retention
    from documents import services as documents

    if frozen(target) is not None:
        return frozen(target)
    retention.hold_disposals()
    items = list(_working(target).select_related("document__current_version", "attachment"))
    if not items:
        return None
    rows, pinned = [], []
    for pos, vd in enumerate(items, start=1):
        if vd.document_id:
            version = vd.document.current_version
            if version is None:
                continue
            if documents.disposed(version):
                raise VoteDocumentError(
                    f"The file of \u201c{vd.title}\u201d was removed under the records retention "
                    "schedule. Take it off the list, or add a new version of it in the library."
                )
            rows.append((pos, "library", f"{version.document_id}v{version.number}", version.sha256))
            pinned.append((pos, vd.title, version, None, version.sha256, version.size))
        else:
            a = vd.attachment
            rows.append((pos, "upload", f"a{a.pk}", a.sha256))
            pinned.append((pos, vd.title, None, a, a.sha256, a.size))
    digest = manifest_hash(rows)
    try:
        with transaction.atomic():
            record = VoteDocumentFreeze.objects.create(
                subject_kind=kind_of(target),
                subject_id=target.pk,
                count=len(pinned),
                manifest_sha256=digest,
            )
            for pos, title, version, attachment, sha, size in pinned:
                FrozenVoteDocument.objects.create(
                    freeze=record,
                    position=pos,
                    title=title,
                    version=version,
                    attachment=attachment,
                    sha256=sha,
                    size=size,
                )
            record_event(
                "vote.documents_frozen",
                actor=None,
                target=target,
                metadata={"kind": kind_of(target), "count": len(pinned), "sha256": digest},
            )
    except IntegrityError:
        return frozen(target)
    return record


def verify(record: VoteDocumentFreeze) -> bool:
    """The frozen set still matches its hash."""
    rows = []
    for item in record.items.select_related("version"):
        if item.version_id:
            ref = f"{item.version.document_id}v{item.version.number}"
            rows.append((item.position, "library", ref, item.sha256))
        else:
            rows.append((item.position, "upload", f"a{item.attachment_id}", item.sha256))
    return manifest_hash(rows) == record.manifest_sha256


def _library_visible(user) -> set[int]:
    from documents.models import Document

    return set(Document.objects.for_user(user).values_list("pk", flat=True))


def for_page(target, user) -> dict:
    """What the subject's page shows about its documents to ``user``."""
    record = frozen(target)
    manage = can_manage(target, user) and is_draft(target) and record is None
    visible = None
    out = []
    kind = kind_of(target)
    if record is not None:
        for item in record.items.select_related("version"):
            if item.version_id:
                visible = _library_visible(user) if visible is None else visible
                if item.version.document_id not in visible:
                    continue  # not a document this person may see in the library
            out.append(
                {
                    "title": item.title,
                    "url": reverse(f"{kind}_document_file", args=[target.pk, item.pk]),
                    "version": item.version.number if item.version_id else None,
                    "sha256": item.sha256,
                    "size": item.size,
                }
            )
    elif can_manage(target, user):
        for vd in _working(target).select_related("document"):
            out.append({"title": vd.title, "pk": vd.pk, "library": bool(vd.document_id)})
    library = []
    if manage:
        from documents.models import Document, Visibility

        library = list(
            Document.objects.for_user(user)
            .filter(visibility=Visibility.OWNERS, archived=False, current_version__isnull=False)
            .order_by("title")
            .values_list("pk", "title")[:300]
        )
    return {
        "vote_documents_library": library,
        "vote_documents": out,
        "vote_documents_frozen": record,
        "vote_documents_verified": verify(record) if record is not None else None,
        "vote_documents_manage": manage,
        "vote_documents_kind": kind,
        # The page's own words (owner 2026-12-15: a survey's page said "voting").
        "vote_documents_opens": "the survey opens" if kind == "survey" else "voting opens",
        "vote_documents_max_mb": MAX_BYTES // (1024 * 1024),
    }


def email_lines(target) -> str:
    """For the announcement email: titles and the page's link (no files)."""
    record = frozen(target)
    if record is None:
        return ""
    titles = [item.title for item in record.items.all()]
    if not titles:
        return ""
    link = settings.PORTAL_BASE_URL + reverse(PAGES[kind_of(target)], args=[target.pk])
    listed = "\n".join(f"- {t}" for t in titles)
    return f"Documents for this {kind_of(target)} (read them in the portal):\n{listed}\n{link}\n\n"


def serve(request, target, item_id: int):
    """Stream one frozen document after the subject's own check (the caller
    fetched ``target`` with it): the pinned library version for someone who
    may see the document, or the uploaded PDF."""
    from documents import attachments
    from documents.views import send_version

    record = frozen(target)
    item = (
        record.items.filter(pk=item_id).select_related("version__document").first()
        if record
        else None
    )
    if item is None:
        raise Http404
    if item.version_id:
        document = item.version.document
        if document.pk not in _library_visible(request.user):
            raise Http404
        return send_version(request, document, item.version)
    with system_access("vote document upload"):
        return attachments.serve(request, target, item.attachment_id)


def protected_version_ids() -> set[int]:
    """Library versions pinned by a vote record (never disposed of, D109)."""
    return set(
        FrozenVoteDocument.objects.filter(version__isnull=False).values_list(
            "version_id", flat=True
        )
    )


def require_view(kind: str, target, user) -> None:
    """The subject's own page check, for the file and manage endpoints."""
    if kind == "survey":
        from governance import surveys

        if not surveys.can_view(target, user):
            raise Http404
        return
    if not policy.can(user, "vote.view"):
        raise PermissionDenied
    if kind == "vote" and target.status == VoteStatus.DRAFT and not policy.can(user, "vote.manage"):
        raise Http404
