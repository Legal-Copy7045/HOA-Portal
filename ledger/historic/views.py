"""Finance → Historic data (D129): upload a package, see the preview with
its checks, map its categories, import it, and decide corrections.

Finance readers see the page (``historic.view``); the manager may upload and
preview; mapping, importing and corrections are the board's. The stored file
is streamed only after the permission and scan checks. Each page's URL is in
the feature ``historic_import``: switched off, 404.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_POST

from audit.services import record_event
from core import policy
from core.uploads import limit_uploads
from ledger.historic import package as hpkg
from ledger.historic import services
from ledger.historic.models import (
    UNAUDITED,
    HistoricBatch,
    HistoricCorrection,
    HistoricUpload,
)


def _view(request):
    policy.require(request.user, "historic.view")


def _record(request, pk_) -> HistoricUpload:
    _view(request)
    return get_object_or_404(HistoricUpload.objects.select_related("uploaded_by"), pk=pk_)


def _page(request, *, error: str = "", status: int = 200):
    corrections = []
    for c in services.pending_corrections():
        corrections.append({"c": c, "changes": services.changed_fields(c)})
    return render(
        request,
        "ledger/historic/import.html",
        {
            "uploads": HistoricUpload.objects.select_related("uploaded_by", "batch")[:30],
            "batches": HistoricBatch.objects.select_related("committed_by")[:30],
            "corrections": corrections,
            "error": error,
            "max_mb": hpkg.MAX_BYTES // (1024 * 1024),
            "unaudited": UNAUDITED,
            "last_month": services.last_month(),
            "can_upload": policy.can(request.user, "historic.upload"),
            "can_decide": policy.can(request.user, "historic.decide"),
            # D-HISTORY-CLOSE: once the history is in, close it in one go.
            "can_close_history": policy.can(request.user, "books.view"),
        },
        status=status,
    )


@csrf_exempt  # the size limit is in place before the body is read; CSRF checked below
@login_required
def historic_import(request):
    _view(request)
    if request.method == "POST":
        policy.require(request.user, "historic.upload")
        if not limit_uploads(request, hpkg.MAX_BYTES):
            return _page(request, error="A package must be 5 MB or smaller.", status=413)
        return _upload(request)
    return _page(request)


@csrf_protect
def _upload(request):
    if getattr(request, "upload_too_large", False):
        return _page(request, error="A package must be 5 MB or smaller.", status=413)
    try:
        record = services.upload(request.FILES.get("file"), actor=request.user, request=request)
    except services.HistoricError as exc:
        return _page(request, error=str(exc), status=400)
    return redirect("historic_upload", pk=record.pk)


@login_required
@require_GET
def historic_upload(request, pk):
    """The preview (nothing written) or, once imported, what the import did."""
    record = _record(request, pk)
    context = {
        "record": record,
        "scan": services.latest_scan(record),
        "scan_ok": services.scan_ok(record),
        "unaudited": UNAUDITED,
        "can_commit": policy.can(request.user, "historic.commit"),
        "can_map": policy.can(request.user, "historic.map"),
        "can_upload": policy.can(request.user, "historic.upload"),
        "can_note": policy.can(request.user, "historic.note"),
        "start_from_history": False,
    }
    if context["scan_ok"]:
        try:
            view = services.preview(record)
        except services.HistoricError as exc:
            context["read_error"] = str(exc)
        else:
            context.update(
                view=view,
                totals=view.totals,
                fingerprint=view.fingerprint(),
                problems=view.package.problems[:200],
                problem_count=len(view.package.problems),
                funds=hpkg.FUNDS,
                summary=view.difference_summary,
            )
            if view.batch is not None and policy.can(request.user, "books.start_from_history"):
                from ledger.books import start_history

                context["start_from_history"] = start_history.offered()
    return render(request, "ledger/historic/upload.html", context)


@login_required
@require_POST
def historic_upload_action(request, pk):
    record = _record(request, pk)
    action = request.POST.get("do", "")
    try:
        if action == "commit":
            batch = services.commit(
                record, expect=request.POST.get("expect", ""), actor=request.user, request=request
            )
            t = batch.counts
            d = t.get("differences", {})
            messages.success(
                request,
                f"Imported: {t.get('new', 0)} new row(s), {t.get('skipped', 0)} already imported, "
                f"{t.get('changed', 0)} correction(s) for the board to decide. "
                f"{d.get('before', 0)} months differ before explanations, {d.get('after', 0)} "
                f"after, {d.get('noted', 0)} noted.",
            )
        elif action == "map":
            policy.require(request.user, "historic.map")
            saved = 0
            for key, account in request.POST.items():
                if not key.startswith("map__") or not account:
                    continue
                _prefix, side, code = key.split("__", 2)
                services.save_mapping(
                    side=side, code=code, account=account, actor=request.user, request=request
                )
                saved += 1
            messages.success(
                request, f"Mapping saved ({saved} categor{'y' if saved == 1 else 'ies'})."
            )
        elif action == "note":
            made = services.note_differences(
                record,
                request.POST.getlist("month"),
                reason=request.POST.get("reason", ""),
                actor=request.user,
                request=request,
            )
            messages.success(
                request,
                f"Noted {len(made)} month{'s' if len(made) != 1 else ''}. A note changes no "
                "figure.",
            )
        elif action == "note_rounding":
            made = services.note_rounding(record, actor=request.user, request=request)
            messages.success(
                request,
                f"Noted {len(made)} difference{'s' if len(made) != 1 else ''} under $1 as "
                "rounding. A note changes no figure.",
            )
        elif action == "rescan":
            services.rescan(record, actor=request.user, request=request)
        else:
            raise Http404
    except services.HistoricError as exc:
        messages.error(request, str(exc))
    return redirect("historic_upload", pk=record.pk)


@login_required
@require_POST
def historic_correction_decide(request, pk):
    _view(request)
    policy.require(request.user, "historic.decide")
    correction = get_object_or_404(HistoricCorrection, pk=pk)
    accept = request.POST.get("decision") == "accept"
    try:
        services.decide(
            correction,
            accept=accept,
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except services.HistoricError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Correction accepted: the new figure is a new version; the earlier one stays on record."
            if accept
            else "Correction rejected: the figure stays as it was.",
        )
    return redirect(f"{_url('historic_import')}#corrections")


def _url(name):
    from django.urls import reverse

    return reverse(name)


def _private(response):
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"


@login_required
@require_GET
def historic_upload_file(request, pk):
    """The package as uploaded (the evidence), after the scan check."""
    from documents.validation import download_filename

    record = _record(request, pk)
    if not services.scan_ok(record):
        raise Http404
    record_event(
        "historic.file_downloaded",
        actor=request.user,
        request=request,
        target=record,
        metadata={"upload_id": record.pk, "kind": record.kind},
    )
    content_type = "application/zip" if record.kind == "zip" else services.XLSX_TYPE
    response = FileResponse(
        record.file.open("rb"),
        as_attachment=True,
        filename=download_filename(record.original_filename, content_type),
        content_type=content_type,
    )
    _private(response)
    return response


@login_required
@require_GET
def historic_template(request, fmt):
    """The template: a package with one fictional example row per file
    (refused if imported unchanged) and its manifest; or the workbook."""
    _view(request)
    if fmt == "zip":
        body, content_type = services.template_zip(), "application/zip"
    else:
        body, content_type = services.template_xlsx(), services.XLSX_TYPE
    record_event(
        "historic.template_downloaded",
        actor=request.user,
        request=request,
        metadata={"format": fmt},
    )
    response = HttpResponse(body, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="historic-template.{fmt}"'
    _private(response)
    return response


@login_required
@require_GET
def historic_howto(request):
    _view(request)
    return render(
        request,
        "ledger/historic/howto.html",
        {"howto": services.HOWTO, "files": hpkg.FILES, "unaudited": UNAUDITED},
    )


@login_required
@require_GET
def historic_lines(request):
    """The imported lines behind a Finance insights figure (owner,
    2026-11-30: the operating tile shows its working, each figure linking to
    its source): one fiscal year, filtered by fund and kind. Read-only;
    finance readers only. ``fy``, ``fund`` and ``kind`` are checked against
    their known values; anything else is ignored."""
    from ledger import insights
    from ledger.historic import budgets as historic_budgets

    _view(request)
    fy = insights.choose_year(request.GET.get("fy"))
    fund = request.GET.get("fund", "")
    fund = fund if fund in hpkg.FUNDS else ""
    kind = request.GET.get("kind", "")
    kind = kind if kind in historic_budgets.LINE_KINDS else ""
    rows = historic_budgets.lines_for(fy, fund=fund, kind=kind)
    return render(
        request,
        "ledger/historic/lines.html",
        {
            "fiscal_year": fy,
            "fund": fund,
            "kind": kind,
            "rows": rows,
            "total": sum(r["amount"] for r in rows),
            "unaudited": UNAUDITED,
        },
    )
