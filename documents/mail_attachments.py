"""A PDF that goes with a mailing (D-MAIL-ATTACH): a board letter, an announcement, an
owner notice or a paper mailing.

``add`` takes the upload: a PDF only, scanned, then laid out again on upright letter
sheets in a process of its own (``documents.pdf_sheets``), which leaves out links,
scripts, form fields and attached files. Those sheets are kept and are what everybody
gets: behind each paper letter (``behind``) and with each email (``email_file``).

Who may open it: the person who uploaded it, and whoever may read something it goes
with (``open_to``); anyone else gets 404.
"""

from __future__ import annotations

import hashlib
import io

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction

from audit.services import record_event
from core import policy
from core.leftover_files import removed_on_failure
from core.locks import lock
from documents import pdf_sheets
from documents.attachments import attach, attachments_for, current_scan
from documents.models import Attachment, MailAttachment, ScanResult
from documents.scanning import scan
from documents.services import DocumentError, flagged, scan_allows_download
from documents.validation import UploadInfected, UploadRejected, take_upload

MAX_PAGES = 10  # five sheets printed on both sides
MAX_BYTES = 5 * 1024 * 1024  # as laid out: every owner's email carries it
# Whoever writes one of the mailings it can go with.
WRITERS = ("mail.print", "announcement.publish", "letters.write")
HELP = (
    f"A PDF of up to {MAX_PAGES} pages. It goes with every copy, behind the paper letter and "
    "with the email. Save a Word or Excel file as a PDF first."
)
_TITLE_ALSO = " -,&'()."


class AttachmentError(ValueError):
    """The file can't go with a mailing; the message is safe to show."""


def title_of(filename: str) -> str:
    """The file's name as people read it and the letter can print it. Nothing in it can
    become a placeholder or bold type in a letter."""
    from core import pdf

    base = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = "".join(c if c.isalnum() or c in _TITLE_ALSO else " " for c in pdf.safe_text(stem))
    return " ".join(stem.split())[:100].strip(" -,.") or "Attachment"


def add(uploaded, *, actor, request=None) -> MailAttachment:
    if not any(policy.can(actor, action) for action in WRITERS):
        raise PermissionDenied
    try:
        uploaded, _kind = take_upload(uploaded, allowed={"pdf"})
    except UploadInfected as exc:
        raise AttachmentError(str(flagged(str(exc), actor, actor=actor, request=request))) from exc
    except UploadRejected as exc:
        raise AttachmentError(f"The attachment was not added. {exc}") from exc
    result = scan(uploaded)[0]
    if result == ScanResult.INFECTED:
        words = "The file was flagged by the malware scanner and was not stored."
        raise AttachmentError(str(flagged(words, actor, actor=actor, request=request)))
    if not scan_allows_download(result):
        raise AttachmentError(
            "The malware scanner did not answer, so the attachment was not added. Try again in a "
            "few minutes."
        )
    uploaded.seek(0)
    data = uploaded.read()
    key = {
        "uploaded_by": actor,
        "sha256": hashlib.sha256(data).hexdigest(),
        "title": title_of(uploaded.name),
    }
    found = MailAttachment.objects.filter(**key).first()
    if found is not None and _readable(found):
        return found
    laid = _laid_out(data)
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        # Its own name: ``attach`` locks by the attachment's number, which may equal a person's.
        lock("mail_attachment_upload", actor.pk)
        found = MailAttachment.objects.filter(**key).first()  # a double press
        if found is not None and _readable(found):
            return found
        made = found or MailAttachment.objects.create(pages=laid.printed, **key)
        file = SimpleUploadedFile(f"{made.title}.pdf", laid.data, "application/pdf")
        try:
            written.append(attach(made, file, actor=actor, allowed={"pdf"}, request=request).file)
        except DocumentError as exc:
            raise AttachmentError(str(exc)) from exc
        if not ready(made):  # the scanner went away in between: nothing is kept
            raise AttachmentError(
                "The malware scanner did not answer, so the attachment was not added. Try again "
                "in a few minutes."
            )
        if found is None:
            record_event(
                "mail_attachment.added",
                actor=actor,
                request=request,
                target=made,
                metadata={"attachment_id": made.pk, "pages": made.pages},
            )
    return made


def _laid_out(data: bytes) -> pdf_sheets.Sheets:
    laid = pdf_sheets.mail(data, MAX_PAGES)
    if laid.locked:
        raise AttachmentError(
            "The attachment is locked with a password. Save a copy without one, then upload that."
        )
    if laid.total > MAX_PAGES:
        raise AttachmentError(
            f"The attachment has {laid.total} pages; at most {MAX_PAGES} can go with a mailing."
        )
    if laid.too_large or len(laid.data) > MAX_BYTES:
        raise AttachmentError(
            f"The attachment is too large to mail and email: at most "
            f"{MAX_BYTES // (1024 * 1024)} MB. Save it with smaller pictures and try again."
        )
    if not laid.printed:
        raise AttachmentError(
            "The attachment can't be printed: the PDF is damaged, or parts of it are hidden. "
            'Open it, choose Print, then "Save as PDF", and upload that copy.'
        )
    return laid


# --- Reading ------------------------------------------------------------------------------


def _files(attachment: MailAttachment) -> list[Attachment]:
    """Its scanned file; more than one when it was uploaded again after the file was lost."""
    return [f for f in attachments_for(attachment) if scan_allows_download(current_scan(f))]


def ready(attachment: MailAttachment) -> bool:
    return bool(_files(attachment))


def _readable(attachment: MailAttachment) -> bool:
    try:
        email_file(attachment)
    except AttachmentError:
        return False
    return True


def get(pk) -> MailAttachment | None:
    """For a mailing that names it; a page asks ``open_to``."""
    return MailAttachment.objects.filter(pk=pk).first() if pk else None


def email_file(attachment: MailAttachment) -> tuple[str, bytes, str]:
    """As ``EmailMessage`` takes it: wide pages are upright on a screen."""
    files = _files(attachment)
    if not files:
        raise AttachmentError("The attachment can't be used: it did not pass the malware scan.")
    fault = None
    for found in files:
        try:
            with found.file.open("rb") as f:
                return f"{attachment.title}.pdf", f.read(), "application/pdf"
        except Exception as exc:  # the file store's own errors are no OSError (S3: botocore's)
            fault = exc
    raise AttachmentError("The attachment's file can't be read.") from fault


def sheets(attachment: MailAttachment) -> bytes:
    """As it is printed: every page upright on its sheet, a wide one lying on its side."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(email_file(attachment)[1])))
    for page in writer.pages:
        if "/Rotate" in page:
            del page["/Rotate"]
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def behind(letter: bytes, attachment: MailAttachment) -> bytes:
    """``letter`` with the attachment's pages after it."""
    from core import pdf_pages

    return pdf_pages.followed_by([letter], sheets(attachment))


def line(attachment: MailAttachment) -> str:
    """What the letter and the email say about it."""
    return f"Attached: {attachment.words}."


def open_to(user, pk) -> MailAttachment | None:
    """The attachment, for someone who may open it."""
    from comms.services import mail_attachment_shown

    found = get(pk)
    if found is None:
        return None
    if (
        found.uploaded_by_id == user.pk
        or policy.can(user, "letters.view")
        or mail_attachment_shown(user, found.pk)
    ):
        return found
    return None


def chosen(user, pk, *, kept: int | None = None) -> MailAttachment | None:
    """The attachment a form names: one this person uploaded, or the one already on what
    they are changing (``kept``)."""
    found = get(int(pk)) if str(pk or "").isdecimal() and len(str(pk)) < 12 else None
    if found is None or (found.uploaded_by_id != user.pk and found.pk != kept):
        return None
    return found
