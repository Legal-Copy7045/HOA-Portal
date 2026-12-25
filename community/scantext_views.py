"""The board's check list for scanned governing documents (D-SCAN-TEXT).

Each line where the two readings of a scan disagree is shown beside its
page's picture; a board member picks the reading that matches the page, or
types the line as printed. Board only (``community.manage_rules``); a
reading of a document that is no longer listed is not found.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from audit.services import record_event
from community import docread, scantext
from community.models import ScanLine, ScanPage, ScanReading
from core import policy


def _listed_reading(pk: int) -> ScanReading:
    reading = get_object_or_404(
        ScanReading.objects.select_related("document", "version", "output_version"),
        pk=pk,
        state=ScanReading.State.DONE,
        pages__gt=0,
    )
    if not any(d.pk == reading.document_id for _kind, d in docread.sources().all()):
        raise Http404
    return reading


VIEWED_KEY = "scan_pages_viewed"  # the reading last recorded in this session


def _record_view(request, reading) -> None:
    """The pictures are of a board document: on record like a view of it (#433 SEC-001), once
    a session until another reading is opened: every line saved comes back to the page, and a
    row for each would push other people's views out of the access history (SIR-511)."""
    if request.session.get(VIEWED_KEY) == reading.pk:
        return
    record_event(
        "setup.scan_pages_viewed",
        actor=request.user,
        request=request,
        target=reading.document,
        metadata={"reading": reading.pk},
    )
    request.session[VIEWED_KEY] = reading.pk


@login_required
def scan_check(request, pk):
    policy.require(request.user, scantext.PERMISSION)
    reading = _listed_reading(pk)
    current = scantext.reading_for(reading.document.current_version)
    _record_view(request, reading)
    return render(
        request,
        "community/setup/scan_check.html",
        {
            "reading": reading,
            "document": reading.document,
            "replaced": current is not None and current.pk != reading.pk,
            "pages": scantext.check_list(reading),
            "open": scantext.unchecked(reading),
            "once": scantext.once_only_pages(reading),
            "can_again": not scantext.nothing_to_gain(current or reading),
            "back": reverse("setup_step", args=["documents"]) + "#governing-documents",
            "Choice": scantext._models().ScanLineCheck.Choice,
        },
    )


@login_required
@require_POST
def scan_check_line(request, pk):
    policy.require(request.user, scantext.PERMISSION)
    line = get_object_or_404(ScanLine.objects.select_related("page__reading__document"), pk=pk)
    reading = _listed_reading(line.page.reading_id)
    try:
        scantext.check_line(
            line,
            choice=request.POST.get("choice", ""),
            typed=request.POST.get("text", ""),
            actor=request.user,
            request=request,
        )
    except scantext.ScanTextError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Line {line.first + 1} of page {line.page.number} checked.")
    return redirect(reverse("setup_scan_check", args=[reading.pk]) + f"#page-{line.page.number}")


@login_required
@require_POST
def scan_read_again(request, pk):
    """Read a listed scanned document again (a failed reading, or one made
    while Gemini was off or busy)."""
    policy.require(request.user, scantext.PERMISSION)
    from documents.models import Document

    document = get_object_or_404(
        Document.objects.for_user(request.user).select_related("current_version"), pk=pk
    )
    try:
        scantext.request_again(document, actor=request.user, request=request)
    except scantext.ScanTextError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Reading the scanned pages of {document.title}.")
    return redirect(reverse("setup_step", args=["documents"]) + "#governing-documents")


@login_required
def scan_page_picture(request, pk):
    """One page's picture, streamed after the checks above."""
    policy.require(request.user, scantext.PERMISSION)
    page = get_object_or_404(ScanPage, pk=pk)
    reading = _listed_reading(page.reading_id)
    if not page.image:
        raise Http404
    _record_view(request, reading)  # opened by its own address, without the check page
    response = FileResponse(page.image.open("rb"), content_type="image/png")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
