"""The Treasurer's monthly disbursement register page (G-11)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from core import policy
from operations import register as reg


def _month(request) -> str:
    raw = (request.GET.get("month") or request.POST.get("month") or "").strip()
    if not raw:
        today = timezone.localdate()
        last = today.replace(day=1) - datetime.timedelta(days=1)
        return f"{last:%Y-%m}"
    try:
        start, _end = reg.month_bounds(raw)
    except reg.RegisterError as exc:
        raise Http404 from exc
    if not 2000 <= start.year <= 2200:
        raise Http404
    return f"{start:%Y-%m}"


@login_required
def disbursement_register(request):
    policy.require(request.user, reg.VIEW)
    month = _month(request)
    if request.method == "POST":
        try:
            reg.sign(
                month,
                actor=request.user,
                note=request.POST.get("note", ""),
                shown=request.POST.get("shown", ""),
                request=request,
            )
        except reg.RegisterError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"The {month} register is signed.")
        return redirect(f"{reverse('treasurer_register')}?month={month}")
    today = timezone.localdate()
    months = []
    day = today.replace(day=1)
    for _ in range(24):
        months.append(f"{day:%Y-%m}")
        day = (day - datetime.timedelta(days=1)).replace(day=1)
    data = reg.register(month, actor=request.user)
    return render(
        request,
        "operations/disbursement_register.html",
        {
            "r": data,
            "month": month,
            "months": months,
            "can_sign": policy.can(request.user, reg.SIGN)
            and reg.capacity_of(request.user, treasurer_paid=True) is not None,
        },
    )
