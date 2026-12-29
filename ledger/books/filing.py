"""Each closed month's financial statements, filed in Documents (owner
2026-12-12: "for each month close, build and put it into the documents").

When a month closes (by a board member or the automatic close), the worker
builds the month's statements PDF on the official basis, the same PDF the
Financial statements page downloads with its month-end sections, and files
it in the board-only folder ``FOLDER`` (board, manager and auditor see it;
never owners: it lists homes' unpaid balances). A month closed again after a
reopen gets a new version of the same document, so the history stays.
"""

from __future__ import annotations

import datetime

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.books import periods, statements

FOLDER = "Financial statements (board)"


class FilingError(ValueError):
    pass


def title_for(key: str) -> str:
    return f"Financial statements: {statements.period_for(month=key)['label']}"


def _folder():
    from documents import services as documents
    from documents.models import Folder, Visibility

    existing = Folder.objects.filter(parent__isnull=True, name=FOLDER).first()
    if existing is not None:
        if existing.visibility != Visibility.BOARD:
            raise FilingError(
                f'The "{FOLDER}" folder is not board only; ask a board member to fix it.'
            )
        return existing
    return documents.create_folder(name=FOLDER, visibility=Visibility.BOARD, actor=SYSTEM)


def filed_document(key: str):
    """The month's filed statements document, if any."""
    from documents.models import Document

    with system_access("books: filed statements"):
        return (
            Document.objects.unscoped("filed statements")
            .filter(folder__parent__isnull=True, folder__name=FOLDER, title=title_for(key))
            .first()
        )


def file_month(key: str):
    """Build and file the statements of closed month ``key``; returns the
    document (None when the month is not closed, e.g. reopened since)."""
    from documents import services as documents
    from documents.models import Category

    if not periods.is_closed_period(key):
        return None
    period = statements.period_for(month=key)
    s = statements.statement_set(period)
    data = pdf.render(statements.pdf_paragraphs(s), title=f"Financial statements {period['label']}")
    upload = SimpleUploadedFile(
        f"financial-statements-{key}.pdf", data, content_type="application/pdf"
    )
    with transaction.atomic():
        earlier = filed_document(key)
        try:
            if earlier is not None:
                documents.add_version(
                    earlier, file=upload, note="The month was closed again", actor=SYSTEM
                )
                document = earlier
            else:
                document = documents.create_document(
                    title=title_for(key),
                    category=Category.FINANCIAL,
                    visibility="board",
                    folder=_folder(),
                    file=upload,
                    description=(
                        "Built and filed by the portal when the month closed: balance sheet, "
                        "income and expenses, budget against actual, cash flow, variance, "
                        "owner and vendor balances by age and the roll-forwards."
                    ),
                    dated_on=period["end"],
                    actor=SYSTEM,
                )
        except documents.DocumentError as exc:
            raise FilingError(str(exc)) from exc
        document.refresh_from_db()
        record_event(
            "books.statements_filed",
            target=document,
            metadata={
                "period": key,
                "version": document.current_version.number,
                "basis": s["basis_key"],
            },
        )
    return document


FILE_WITHIN = datetime.timedelta(days=60)


def file_missing(now=None) -> int:
    """Daily: file the statements of a month closed lately that still has none, or only
    those of an earlier close, because filing them kept failing (the virus scanner was
    down)."""
    from ledger.books.models import CloseHow
    from ledger.tasks import file_month_statements

    now = now or timezone.now()
    count = 0
    for key, close in periods.standing_closes().items():
        # An hour: the close's own job may still be on its way.
        if not now - FILE_WITHIN < close.closed_at < now - datetime.timedelta(hours=1):
            continue
        if close.how == CloseHow.PAST:
            continue
        document = filed_document(key)
        if document is None or document.current_version.uploaded_at < close.closed_at:
            file_month_statements.defer(period=key)
            count += 1
    return count


def after_close(key: str) -> None:
    """Queue the filing once the close has committed (``close.close_month``)."""
    from ledger.tasks import file_month_statements

    transaction.on_commit(lambda: file_month_statements.defer(period=key))
