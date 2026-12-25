"""Community settings as a workbook (D-RULESBOOK): download every setting,
upload the filled workbook, see each change with its citation, confirm.
Board only (``community.manage_rules``), as Community settings' Edit.

The uploaded file is read in memory and never stored (it holds the
community's settings, no personal data); nothing from it is logged.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_POST

from community import rules_workbook as rw
from community import services
from core import policy
from core.uploads import limit_uploads


def _page(request, *, error: str = "", status: int = 200):
    return render(
        request,
        "community/rules_workbook.html",
        {"error": error, "max_mb": rw.MAX_BYTES // 1_000_000, "blank_word": rw.BLANK_WORD},
        status=status,
    )


@csrf_exempt  # so the size limit is in place before the body is read; checked below
@login_required
def rules_workbook(request):
    """Download the workbook, or upload it for a preview (nothing saved)."""
    policy.require(request.user, rw.PERMISSION)
    if request.method == "POST":
        if not limit_uploads(request, rw.MAX_BYTES):
            return _too_large(request)
        return _preview(request)
    return _page(request)


def _too_large(request):
    return _page(
        request,
        error=f"The workbook must be {rw.MAX_BYTES // 1_000_000} MB or smaller.",
        status=413,
    )


@csrf_protect
def _preview(request):
    uploaded = request.FILES.get("file")
    if getattr(request, "upload_too_large", False):
        return _too_large(request)
    if uploaded is None:
        return _page(request, error="Choose the workbook to upload.", status=400)
    if not (uploaded.name or "").lower().endswith(".xlsx"):
        return _page(request, error="Upload an Excel workbook (.xlsx).", status=400)
    try:
        result = rw.check(uploaded.read(), actor=request.user)
    except rw.WorkbookError as exc:
        return _page(request, error=str(exc), status=400)
    return render(
        request,
        "community/rules_workbook_check.html",
        {"result": result, "token": rw.sign(result, actor=request.user) if result.to_save else ""},
    )


@login_required
@require_GET
def rules_workbook_download(request):
    policy.require(request.user, rw.PERMISSION)
    data = rw.export_xlsx(actor=request.user)
    response = HttpResponse(
        data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    name = f"community-settings-{timezone.localdate():%Y-%m-%d}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
def rules_workbook_apply(request):
    policy.require(request.user, rw.PERMISSION)
    try:
        done = rw.apply(request.POST.get("token", ""), actor=request.user, request=request)
    except rw.WorkbookError as exc:
        return _page(request, error=str(exc), status=400)
    parts = [f"{done['saved']} setting{'s' if done['saved'] != 1 else ''} saved"]
    if done["waiting"]:
        parts.append(
            f"{done['waiting']} change{'s' if done['waiting'] != 1 else ''} waiting for another "
            "board member or the notice period"
        )
    if done["left_out"]:
        parts.append(
            f"{len(done['left_out'])} not saved because they changed since the preview: "
            "upload the workbook again to see why"
        )
    messages.success(request, "From the workbook: " + "; ".join(parts) + ".")
    if done["auto_post_on"]:
        messages.info(request, services.AUTO_POST_ON)
    return redirect("community_settings")
