"""The board's Site use page and its CSV export (analytics.services)."""

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET

from analytics import services, setup_funnel
from analytics.recorder import DEVICES, ROLE_LABELS, ROLES
from core import policy


@login_required
@require_GET
def site_use(request):
    policy.require(request.user, services.PERMISSION)
    filters = services.parse_filters(request.GET)
    data = services.report(
        actor=request.user, filters=filters, from_page=request.GET.get("page", "")
    )
    return render(
        request,
        "analytics/site_use.html",
        {
            **data,
            "funnel": setup_funnel.report(actor=request.user, filters=filters, request=request),
            "filters": filters,
            "role_choices": [(r, ROLE_LABELS[r]) for r in ROLES],
            "device_choices": [
                (d, "Phone" if d == "phone" else "Computer or tablet") for d in DEVICES
            ],
            "keep_months": services.KEEP_MONTHS,
            "fewer": services.FEWER,
            "query": urlencode(
                {
                    "from": filters.start,
                    "to": filters.end,
                    "role": filters.role,
                    "device": filters.device,
                }
            ),
        },
    )


@login_required
@require_GET
def site_use_export(request):
    policy.require(request.user, services.PERMISSION)
    filters = services.parse_filters(request.GET)
    body = services.export_csv(actor=request.user, filters=filters, request=request)
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="site-use-{filters.start}-to-{filters.end}.csv"'
    )
    return response
