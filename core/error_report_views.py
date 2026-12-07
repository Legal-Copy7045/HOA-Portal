"""Server > Error reports (0.82.0, owner 2026-12-07): the last week of
problems the portal recorded, grouped, and a support file to send the
maintainer. Sysadmins only (``system.view_status``, like System status and
the incident timeline); each export is audited by its format and how many
kinds of problem, never its content. See ``core/issue_log.py``."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.services import record_event
from community import site_time
from core import issue_log, policy

FORMATS = {"json": ("application/json", "json"), "text": ("text/plain", "txt")}


@login_required
def error_reports(request):
    policy.require(request.user, "system.view_status")
    data = issue_log.report()
    return render(
        request,
        "core/error_reports.html",
        {
            "data": data,
            "window_days": issue_log.RETENTION_DAYS,
            "site_tz": site_time.name(),
        },
    )


@login_required
@require_POST
def error_reports_export(request):
    policy.require(request.user, "system.view_status")
    kind = request.POST.get("format", "json")
    if kind not in FORMATS:
        kind = "json"
    data = issue_log.report()
    body = issue_log.as_json(data) if kind == "json" else issue_log.as_text(data)
    record_event(
        "system.error_report_exported",
        request=request,
        actor=request.user,
        metadata={"kind": kind, "groups": data["groups"]},
    )
    content_type, ext = FORMATS[kind]
    response = HttpResponse(body, content_type=f"{content_type}; charset=utf-8")
    stamp = timezone.now().strftime("%Y-%m-%d-%H%M")
    response["Content-Disposition"] = f'attachment; filename="error-report-{stamp}.{ext}"'
    response["Cache-Control"] = "no-store"
    return response
