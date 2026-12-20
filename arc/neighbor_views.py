"""Import home neighbors (D176): the board uploads each home's left and
right neighbors and other affected homes (CSV or Excel), the file is checked
and scanned, a dry run shows what would change, and the board confirms.
Board only, the permission of the Home neighbors page (``arc.configure``).

Nothing from the file is logged or audited except counts.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_POST

from arc import neighbor_import as ni
from arc.models import NeighborImport
from community import register_import as ri
from core import policy
from core.uploads import limit_uploads

PERMISSION = ni.PERMISSION


def _record(request, pk) -> NeighborImport:
    policy.require(request.user, PERMISSION)
    return get_object_or_404(NeighborImport.objects.select_related("uploaded_by"), pk=pk)


def _keep_days() -> int:
    from django.conf import settings

    return settings.REGISTER_IMPORT_FILE_DAYS


def _page(request, *, error: str = "", status: int = 200):
    return render(
        request,
        "arc/neighbor_import.html",
        {
            "history": NeighborImport.objects.select_related("uploaded_by", "imported_by")[:20],
            "error": error,
            "max_mb": ri.MAX_BYTES // 1_000_000,
            "keep_days": _keep_days(),
            "columns": ni.INSTRUCTIONS,
        },
        status=status,
    )


@csrf_exempt  # so the size limit is in place before the body is read; checked below
@login_required
def neighbor_import(request):
    """Step 1: the upload form (and earlier uploads)."""
    policy.require(request.user, PERMISSION)
    if request.method == "POST":
        if not limit_uploads(request, ri.MAX_BYTES):
            return _too_large(request)
        return _upload(request)
    return _page(request)


def _too_large(request):
    return _page(
        request,
        error=f"A home neighbors file must be {ri.MAX_BYTES // 1_000_000} MB or smaller.",
        status=413,
    )


@csrf_protect
def _upload(request):
    uploaded = request.FILES.get("file")
    if getattr(request, "upload_too_large", False):
        return _too_large(request)
    try:
        record = ni.upload(uploaded, actor=request.user, request=request)
    except ni.UploadError as exc:
        return _page(request, error=str(exc), status=400)
    return redirect("arc_neighbor_import_detail", pk=record.pk)


def _preview_rows(result: ni.Check) -> list[dict]:
    """The homes whose neighbors are filled in, for the dry-run table."""
    rows = []
    for number, sides in sorted(result.plans.items()):
        rows.append(
            {
                "number": number,
                "home": result.labels[number],
                "sides": [
                    (ni.SIDE_LABELS[s], ni._label(result, sides[s], s) or "None")
                    for s in ni.SIDES
                    if s in sides
                ],
                "open": number in result.open_requests,
            }
        )
    return rows


@login_required
@require_GET
def neighbor_import_detail(request, pk):
    """Step 2 (the check, nothing written) or, once imported, the summary."""
    record = _record(request, pk)
    context = {
        "record": record,
        "scan": ni.latest_scan(record),
        "scan_ok": ni.scan_ok(record),
        "keep_days": _keep_days(),
    }
    if record.imported_at is not None:
        return render(request, "arc/neighbor_import_done.html", context)
    if record.has_file and context["scan_ok"]:
        try:
            result = ni.check(ni.load(record), actor=request.user)
        except ni.NeighborError as exc:
            context["read_error"] = str(exc)
        else:
            context.update(
                result=result,
                counts=result.counts(),
                rows=_preview_rows(result) if result.ok else [],
                fingerprint=result.fingerprint(),
                nothing_to_do=result.nothing_to_change,
            )
    return render(request, "arc/neighbor_import_check.html", context)


@login_required
@require_POST
def neighbor_import_run(request, pk):
    """Step 3: write it, as the board member pressing the button."""
    record = _record(request, pk)
    choices = {k: v for k, v in request.POST.items() if k.startswith("choice-")}
    try:
        counts = ni.run_import(
            record,
            expect=request.POST.get("expect", ""),
            actor=request.user,
            request=request,
            choices=choices,
        )
    except (ni.UploadError, ni.NeighborError) as exc:
        messages.error(request, str(exc))
    else:
        n = counts["homes_changed"]
        text = f"Neighbors set for {n} home{'s' if n != 1 else ''}."
        if counts.get("changed"):
            text += f" {counts['changed']} changed to the file's."
        messages.success(request, text)
    return redirect("arc_neighbor_import_detail", pk=record.pk)


@login_required
@require_POST
def neighbor_import_rescan(request, pk):
    record = _record(request, pk)
    try:
        ni.rescan(record, actor=request.user, request=request)
    except ni.UploadError as exc:
        messages.error(request, str(exc))
    return redirect("arc_neighbor_import_detail", pk=record.pk)


@login_required
@require_POST
def neighbor_import_remove(request, pk):
    record = _record(request, pk)
    ni.remove_file(record, actor=request.user, request=request)
    messages.success(request, "The file was deleted. The record of the import is kept.")
    if request.POST.get("next") == "list":
        return redirect("arc_neighbor_import")
    return redirect("arc_neighbor_import_detail", pk=record.pk)


@login_required
@require_GET
def neighbor_import_file(request, pk):
    """The stored file, to the board only, after the scan check."""
    from audit.services import record_event
    from documents.validation import download_filename

    record = _record(request, pk)
    if not record.has_file or not ni.scan_ok(record):
        raise Http404
    record_event(
        "arc.neighbors_file_downloaded",
        actor=request.user,
        request=request,
        target=record,
        metadata={"kind": record.kind},
    )
    content_type = "text/csv" if record.kind == "csv" else ni.XLSX_TYPE
    response = FileResponse(
        record.file.open("rb"),
        as_attachment=True,
        filename=download_filename(record.original_filename, content_type),
        content_type=content_type,
    )
    _private(response)
    return response


def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"


@login_required
@require_GET
def neighbor_export(request, fmt):
    """Every home's recorded neighbors in the template's four columns, to
    edit and upload again. Made in memory, never stored, formula-safe;
    audited with the row count only."""
    from django.utils import timezone

    from audit.services import record_event

    policy.require(request.user, PERMISSION)
    if fmt not in ("csv", "xlsx"):
        raise Http404
    rows = ni.export_rows(actor=request.user)
    if fmt == "xlsx":
        body, content_type = ni.export_xlsx(rows), ni.XLSX_TYPE
    else:
        body, content_type = ni.export_csv(rows), "text/csv; charset=utf-8"
    record_event(
        "arc.neighbors_exported",
        actor=request.user,
        request=request,
        metadata={"rows": len(rows), "kind": fmt},
    )
    response = HttpResponse(body, content_type=content_type)
    stamp = timezone.localdate().isoformat()
    response["Content-Disposition"] = f'attachment; filename="home-neighbors-{stamp}.{fmt}"'
    _private(response)
    return response


@login_required
@require_GET
def neighbor_template(request, fmt):
    """The blank file (two EXAMPLE rows and, in the workbook, an
    Instructions sheet)."""
    policy.require(request.user, PERMISSION)
    if fmt == "xlsx":
        body, content_type = ni.template_xlsx(), ni.XLSX_TYPE
    elif fmt == "csv":
        body, content_type = ni.template_csv(), "text/csv; charset=utf-8"
    else:
        raise Http404
    response = HttpResponse(body, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="home-neighbors-template.{fmt}"'
    _private(response)
    return response
