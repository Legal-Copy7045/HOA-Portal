"""Attach validated, scanned files to any object; serve them only after the
caller has fetched the owning object through its scoped manager."""

from __future__ import annotations

import hashlib
import logging

from django.conf import settings
from django.db import transaction
from django.http import FileResponse, Http404

from audit.services import record_event
from core.leftover_files import removed_on_failure
from core.locks import lock
from documents.models import Attachment, ScanResult
from documents.scanning import detail_of, scan
from documents.services import (
    DocumentError,
    InfectedUpload,
    record_infected,
    scan_allows_download,
)
from documents.validation import (
    UploadInfected,
    UploadRejected,
    download_filename,
    safe_filename,
    take_upload,
)

IMAGES_AND_PDF = {"pdf", "png", "jpg", "jpeg"}
logger = logging.getLogger(__name__)


def _owner_key(obj) -> tuple[str, str]:
    return obj._meta.label_lower, str(obj.pk)


# 0.88.0 review (B3): files an app has taken off an object (never deleted,
# e.g. an ARC applicant's removal from a draft) do not count toward the
# object's caps. An app registers, by model label, a function returning
# those attachment ids for one object (arc.apps).
_NOT_COUNTED: dict[str, object] = {}


def register_not_counted(label_lower: str, ids_for) -> None:
    _NOT_COUNTED[label_lower] = ids_for


def counted_attachments(obj):
    """The object's files that count toward its caps."""
    files = attachments_for(obj)
    ids_for = _NOT_COUNTED.get(obj._meta.label_lower)
    if ids_for is not None:
        removed = ids_for(obj)
        if removed:
            files = files.exclude(pk__in=list(removed))
    return files


def _infected(words: str, obj, actor, request) -> InfectedUpload:
    """A file the malware scan flagged is refused and never stored; that it came is recorded
    (#768). A caller whose own transaction undoes the record uses ``keeps_infected``."""
    exc = InfectedUpload(words)
    exc.recorded = record_infected(obj, actor=actor, request=request).pk
    return exc


def attach(
    obj,
    uploaded,
    *,
    actor,
    label: str = "",
    allowed: set[str] | None = None,
    request=None,
    label_max: int | None = None,
) -> Attachment:
    """``label_max``: most files with this label the object may hold (e.g. an
    owner's own allowance), checked under the same lock as the overall cap so
    parallel uploads cannot pass it (review R2-006)."""
    try:
        uploaded, kind = take_upload(uploaded, allowed=allowed or IMAGES_AND_PDF)
    except UploadInfected as exc:
        raise _infected(str(exc), obj, actor, request) from exc
    except UploadRejected as exc:
        raise DocumentError(str(exc)) from exc
    digest = hashlib.sha256()
    for chunk in uploaded.chunks():
        digest.update(chunk)
    uploaded.seek(0)
    outcome = scan(uploaded)
    result = outcome[0]
    if result == ScanResult.INFECTED:
        words = "The file was flagged by the malware scanner and was not stored."
        raise _infected(words, obj, actor, request)
    owner_type, owner_id = _owner_key(obj)
    attachment = Attachment(
        owner_type=owner_type,
        owner_id=owner_id,
        original_filename=safe_filename(uploaded.name, kind.ext),
        content_type=kind.content_type,
        size=uploaded.size,
        sha256=digest.hexdigest(),
        scan_result=result,
        scan_detail=detail_of(outcome),
        label=label[:200],
        uploaded_by=actor,
    )
    # No record kept, so no file either (stand-in SIR-501).
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        # Lock the owner so two uploads at once cannot both pass the cap. An
        # advisory lock, not a row lock: the owner may be an append-only
        # record, whose rows the runtime role may not lock (core.locks).
        lock(type(obj), obj.pk)
        if counted_attachments(obj).count() >= settings.ATTACHMENTS_PER_OBJECT_MAX:
            raise DocumentError(
                "This item already has the maximum number of files. Ask the board if you need more."
            )
        if label_max is not None and counted_attachments(obj).filter(label=label[:200]).count() >= (
            label_max
        ):
            raise DocumentError(
                f"No more files like this can be added (limit {label_max}). Send the board a"
                " message if there's more to show."
            )
        attachment.file.save("upload", uploaded, save=False)
        written.append(attachment.file)
        attachment.save()
        if result == ScanResult.ERROR:
            # Scanner unavailable at upload: try again shortly (D57).
            from documents import scan_queue

            scan_queue.queue_soon(scan_queue.ATTACHMENT, attachment.pk)
        record_event(
            "attachment.added",
            actor=actor,
            request=request,
            target=obj,
            metadata={"owner_type": owner_type, "scan": result},
        )
    return attachment


MAX_FILES_PER_UPLOAD = 10


def attach_many(
    request,
    obj,
    uploads,
    *,
    actor,
    label: str = "",
    allowed: set[str] | None = None,
    label_max: int | None = None,
    error_tags: str = "",
) -> int:
    """Attach several files chosen at once (``<input type=file multiple>``).
    The caller has already checked who may add files to ``obj``. Each file is
    checked on its own; the page is told how many were added and why any was
    refused. Returns the number added. ``error_tags``: tags on the error
    messages, so the page can show them beside the upload that failed."""
    from django.contrib import messages

    uploads = list(uploads)
    added, problems = 0, []
    if len(uploads) > MAX_FILES_PER_UPLOAD:
        problems.append(f"Please add at most {MAX_FILES_PER_UPLOAD} files at a time.")
        uploads = uploads[:MAX_FILES_PER_UPLOAD]
    for uploaded in uploads:
        try:
            attach(
                obj,
                uploaded,
                actor=actor,
                label=label,
                allowed=allowed,
                request=request,
                label_max=label_max,
            )
        except DocumentError as exc:
            name = safe_filename(uploaded.name or "file", "x").rsplit(".", 1)[0][:80]
            problems.append(f"{name}: {exc}")
        else:
            added += 1
    if added:
        messages.success(request, "File added." if added == 1 else f"{added} files added.")
    for problem in problems:
        messages.error(request, problem, extra_tags=error_tags)
    return added


def attachments_for(obj):
    owner_type, owner_id = _owner_key(obj)
    return Attachment.objects.filter(owner_type=owner_type, owner_id=owner_id)


def current_scan(attachment: Attachment) -> str:
    latest = attachment.scans.first()
    return latest.result if latest else attachment.scan_result


def serve(
    request, obj, attachment_id: int, *, exclude_labels=(), exclude_ids=(), inline: bool = False
):
    """``obj`` must already have been fetched through a scoped manager (or, for
    a single-use sign-off link, the link must already have been checked).
    ``exclude_ids``: files taken off the object for this reader (an ARC
    applicant's removal from a draft, 0.88.0)."""
    files = attachments_for(obj)
    if exclude_labels:
        files = files.exclude(label__in=list(exclude_labels))
    if exclude_ids:
        files = files.exclude(pk__in=list(exclude_ids))
    attachment = files.filter(pk=attachment_id).first()
    if attachment is None or not scan_allows_download(current_scan(attachment)):
        raise Http404
    # Open the stored file before logging the download: a file the store no
    # longer holds (lost, restored without media, disposed) is a 404 page with
    # its links, never a bare Server Error, and no download is audited (WT-001).
    try:
        stream = attachment.file.open("rb")
    except (FileNotFoundError, OSError):
        logger.warning(
            "documents.attachment_file_missing",
            extra={"attachment_id": attachment.pk, "owner_type": attachment.owner_type},
        )
        raise Http404 from None
    record_event(
        "attachment.downloaded",
        request=request,
        actor=request.user if request.user.is_authenticated else None,
        target=obj,
        metadata={
            "owner_type": attachment.owner_type,
            "scan": current_scan(attachment),
            # Small previews on a page are logged too, but marked, so the
            # audit log tells a glance from a download (owner's choice).
            "view": "thumbnail" if request.GET.get("view") == "thumb" else "file",
        },
    )
    # ``inline``: a picture the page shows (a thumbnail, a photo opened on tap);
    # still private, never cached, never sniffed, and sandboxed.
    response = FileResponse(
        stream,
        as_attachment=not inline,
        filename=download_filename(attachment.original_filename, attachment.content_type),
        content_type=attachment.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    # A picture opened on its own address is shown in the browser's image viewer,
    # which styles itself inline; it can still run nothing (as the logo, D126).
    response["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        if inline
        else "default-src 'none'; sandbox"
    )
    return response


def pdf_response(data: bytes, filename: str):
    from django.http import HttpResponse

    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


__all__ = ["Http404", "attach", "attach_many", "attachments_for", "pdf_response", "serve"]
